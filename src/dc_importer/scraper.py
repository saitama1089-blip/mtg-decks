"""Import every published deck in a date range; the database decides insert/update/unchanged.

A standalone window discovers events from the source; monthly runs supply their saved event
inventory. Decks are saved in batches with `upsert_decks`; afterwards the worker stores missing
cards. Events are processed oldest first, so a stopped standalone run reports `resume_since`.
"""

import json
import os
import time
from collections import Counter
from collections.abc import Callable
from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg

from .catalog import sync_cards
from .client import data_client, rpc
from .http import BudgetReached, PoliteHTTP, SourceUnavailable, utc_now
from .logs import duration, log
from .models import deck_row
from .mtgtop8 import INDEX, event_url, parse_deck, parse_event, parse_index
from .release import sync_release_dates
from .repository import upsert_decks

# Safety caps, not quotas: a normal daily window (about 90 decks) stays far below them.
BATCH_LIMITS = {
    "max_pages": 20,
    "max_events": 500,
    "max_decks": 2000,
    "max_requests": 3000,
    "max_runtime_minutes": 30,
}
WINDOW_LIMITS = {
    "max_pages": 500,
    "max_events": 10000,
    "max_decks": 10000,
    "max_requests": 10000,
    "max_runtime_minutes": 90,
}
PROGRESS_EVERY = 25  # decks between progress summaries
DECK_BATCH = 100  # decks per upsert_decks call (the RPC accepts at most 100)
# The card step checks the decks saved or changed in these last days, not every deck (that can
# pass the API's statement timeout). A daily run whose card step failed is caught up by the
# next two; `sync-cards` checks every deck.
CARD_SYNC_DAYS = 3


def apply_limits(args):
    defaults = WINDOW_LIMITS if args.full_window else BATCH_LIMITS
    for name, default in defaults.items():
        if getattr(args, name) is None:
            setattr(args, name, default)


def write_json(path: Path, value: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)


def in_window(when: str, since: date, until: date) -> bool:
    return since.isoformat() <= when < until.isoformat()


def validate_discovered_events(events: list[dict], since: date, until: date) -> list[dict]:
    """Check saved discovery data before allowing it to drive any source or database calls."""
    if not isinstance(events, list):
        raise ValueError("Inventory events must be a list")
    checked = {}
    for item in events:
        if not isinstance(item, dict):
            raise ValueError("Invalid inventory event")
        identity = item.get("source_event_id")
        if type(identity) is not int or identity <= 0 or identity in checked:
            raise ValueError("Inventory event IDs must be positive and unique")
        when = item.get("event_date")
        if not isinstance(when, str) or date.fromisoformat(when).isoformat() != when:
            raise ValueError("Invalid inventory event date")
        if not in_window(when, since, until):
            raise ValueError("Inventory event date is outside the requested window")
        url = event_url(identity)
        if item.get("source_url", url) != url or not isinstance(item.get("title"), str):
            raise ValueError("Invalid inventory event URL or title")
        checked[identity] = {**item, "source_url": url}
    return sorted(checked.values(), key=lambda e: (e["event_date"], e["source_event_id"]))


def discover(
    http,
    since: date,
    until: date,
    max_pages: int,
    archive: bool,
    report: dict,
    *,
    checkpoint: dict | None = None,
    save_checkpoint: Callable[[], None] | None = None,
) -> list[dict]:
    """Prefer a matching year archive, then walk newest-first until passing `since`."""
    state = checkpoint if checkpoint is not None else {}
    events = {item["source_event_id"]: item for item in state.get("events", [])}
    seen = set(state.get("seen_urls", []))
    report["listing_pages"] = state.get("listing_pages", report["listing_pages"])
    report["listing_year"] = state.get("listing_year")
    label = str(since.year) if since.year == (until - timedelta(days=1)).year else "date window"

    def save(url: str | None):
        state.update(
            events=sorted(events.values(), key=lambda e: (e["event_date"], e["source_event_id"])),
            events_found=len(events),
            seen_urls=sorted(seen),
            next_url=url,
            listing_pages=report["listing_pages"],
            listing_year=report["listing_year"],
            discovery_complete=url is None,
            discovery_truncated=bool(url),
            updated_at=utc_now(),
        )
        report["events_found"] = len(events)
        if save_checkpoint is not None:
            save_checkpoint()

    def collect(page_events: list[dict]) -> bool:
        kept = 0
        for item in page_events:
            if in_window(item["event_date"], since, until):
                kept += 1
                previous = events.get(item["source_event_id"])
                if previous is not None and previous["event_date"] != item["event_date"]:
                    raise ValueError("The same event was listed with conflicting dates")
                events.setdefault(
                    item["source_event_id"],
                    {**item, "source_url": event_url(item["source_event_id"])},
                )
        dates = sorted(item["event_date"] for item in page_events)
        log.info(
            "Discovering %s: page %d, %d events (%s to %s), %d in range; "
            "%d unique events collected",
            label,
            report["listing_pages"],
            len(page_events),
            dates[0],
            dates[-1],
            kept,
            len(events),
        )
        # Older pages only matter while this page has not yet reached the window start.
        return dates[0] >= since.isoformat()

    log.info("Discovering events dated %s up to (not including) %s", since, until)
    if seen:
        url = state["next_url"]
        log.info(
            "Resuming discovery after %d pages; %d events already collected",
            report["listing_pages"],
            len(events),
        )
    else:
        page = http.page(INDEX)
        root = parse_index(page.text, page.url)
        report["listing_pages"] += 1
        year = since.year if since.year == (until - timedelta(days=1)).year else None
        year_url = root.year_urls.get(year) if archive else None
        report["listing_year"] = year if year_url else None
        if year_url:
            # The root supplies navigation; its recent events are outside this year archive.
            url = year_url
            log.info("Discovery navigation: using All %d Decks", year)
        else:
            url = root.all_url if archive else root.next_url
            if archive and not url:
                raise ValueError("The source no longer exposes its historical listing")
            if not collect(root.events):
                url = None
        seen.add(INDEX)
        save(url)
    while url and report["listing_pages"] < max_pages:
        if url in seen:
            raise ValueError("Pagination repeated a page")
        page = http.page(url)
        parsed = parse_index(page.text, page.url)
        report["listing_pages"] += 1
        seen.add(url)
        url = parsed.next_url if collect(parsed.events) else None
        save(url)
    report["discovery_truncated"] = bool(url)
    if url:
        log.warning("Stopped at the %d-page listing cap before reaching %s", max_pages, since)
    else:
        log.info("Discovery complete: %d unique events in the requested range", len(events))
    return sorted(events.values(), key=lambda e: (e["event_date"], e["source_event_id"]))


class Importer:
    """Fetch each event and its decks; save decks in batches of DECK_BATCH, across events."""

    def __init__(self, args, http, client, report: dict, since: date, until: date):
        self.args = args
        self.http = http
        self.client = client
        self.report = report
        self.since = since
        self.until = until
        self.explicit = bool(args.event_id)
        self.started = time.monotonic()
        self.pending: list[dict] = []  # deck rows fetched but not saved yet
        self.unsaved_since: str | None = None  # event date of the oldest pending deck
        self.current: str | None = None  # event date being processed

    def fail(self, error: Exception | str, **identity):
        self.report["errors"].append({**identity, "error": str(error)[:500]})

    def event(self, position: int, event_id: int):
        if self.report["events_checked"] >= self.args.max_events:
            raise BudgetReached(f"Event cap of {self.args.max_events} reached")
        self.http.check_budget()
        self.report["events_checked"] += 1
        total = self.report["events_found"]
        try:
            page = self.http.page(event_url(event_id))
            parsed = parse_event(page.text, event_id)
            if not self.explicit and not in_window(
                parsed.event["event_date"], self.since, self.until
            ):
                raise ValueError("Returned event date differs from the requested window")
        except ValueError as error:
            log.warning("[event %d/%d] #%d skipped: %s", position, total, event_id, error)
            self.fail(error, event_id=event_id)
            return
        event = parsed.event
        players = f", {event['player_count']} players" if event.get("player_count") else ""
        log.info(
            "[event %d/%d] %s %s (#%d): %d decks, %s%s",
            position,
            total,
            event["event_date"],
            event["title"],
            event_id,
            len(parsed.decks),
            event["platform"],
            players,
        )
        self.report["decks_found"] += len(parsed.decks)
        # The event page already shows its selected deck; only the others need a request.
        order = [parsed.selected_id, *(d for d in parsed.decks if d != parsed.selected_id)]
        for number, deck_id in enumerate(order, 1):
            html = page.text if deck_id == parsed.selected_id else None
            self.deck(event_id, deck_id, f"{number}/{len(order)}", html)
        self.progress(position)

    def deck(self, event_id: int, deck_id: int, label: str, html: str | None = None):
        """Fetch and check one deck, then queue its row for the next batch save."""
        if self.report["deck_attempts"] >= self.args.max_decks:
            raise BudgetReached(f"Deck cap of {self.args.max_decks} reached")
        self.http.check_budget()
        self.report["deck_attempts"] += 1
        try:
            if html is None:
                html = self.http.page(event_url(event_id, deck_id)).text
            parsed = parse_deck(html, event_id, deck_id)
            if not self.explicit and not in_window(
                parsed["event"]["event_date"], self.since, self.until
            ):
                raise ValueError("Returned deck event date differs from the requested window")
            self.report["parsed"] += 1
            row = deck_row(parsed, event_url(event_id, deck_id))
            commanders = " + ".join(
                filter(None, [row["main_commander"], row["secondary_commander"]])
            )
            place = f" (place {row['placement']})" if row["placement"] else ""
            pilot = row["pilot"] or "unknown"
            if self.client is None:
                note = "parsed (dry run)"
            else:
                if not self.pending:
                    self.unsaved_since = parsed["event"]["event_date"]
                self.pending.append(row)
                note = f"ready ({len(self.pending)} waiting to be saved)"
            log.info("  deck %s #%d %s by %s%s: %s", label, deck_id, commanders, pilot, place, note)
        except ValueError as error:
            log.warning("  deck %s #%d failed: %s", label, deck_id, error)
            self.fail(error, event_id=event_id, deck_id=deck_id)
        if len(self.pending) >= DECK_BATCH:
            self.flush()
        if self.report["deck_attempts"] % PROGRESS_EVERY == 0:
            self.progress()

    def flush(self):
        """Save the waiting decks in one upsert_decks call; the database decides each action."""
        if not self.pending:
            return
        try:
            results = upsert_decks(self.client, self.pending)
        except ValueError as error:
            # Keep them pending: resume_since then points at the oldest unsaved event.
            raise ValueError(f"Saving {len(self.pending)} decks failed: {error}") from error
        actions = Counter()
        for row, result in zip(self.pending, results, strict=True):
            action = result.get("action")
            actions[action] += 1
            if action in ("inserted", "updated", "unchanged"):
                self.report[action] += 1
            else:
                deck_id = row["source_deck_id"]
                log.warning("  deck #%s rejected by the database: %s", deck_id, result.get("error"))
                self.fail(result.get("error") or "rejected", deck_id=deck_id)
        log.info(
            "Saved %d decks: %d new, %d updated, %d unchanged%s",
            len(self.pending),
            actions["inserted"],
            actions["updated"],
            actions["unchanged"],
            f", {actions['error']} rejected" if actions["error"] else "",
        )
        self.pending = []
        self.unsaved_since = None

    def progress(self, events_done: int | None = None):
        r = self.report
        elapsed = time.monotonic() - self.started
        saved = r["inserted"] + r["updated"] + r["unchanged"]
        line = (
            f"Progress: {r['deck_attempts']} decks fetched, {saved} saved ({r['inserted']} new, "
            f"{r['updated']} updated, {r['unchanged']} unchanged), {len(self.pending)} waiting, "
            f"{len(r['errors'])} errors; events {r['events_checked']}/{r['events_found']}; "
            f"elapsed {duration(elapsed)}"
        )
        if events_done and events_done < r["events_found"]:
            remaining = elapsed / events_done * (r["events_found"] - events_done)
            line += f"; about {duration(remaining)} left"
        if events_done is None or events_done % 5 == 0 or events_done == r["events_found"]:
            log.info(line)


def summarize(report: dict):
    summary = os.getenv("GITHUB_STEP_SUMMARY")
    if not summary:
        return
    with Path(summary).open("a", encoding="utf-8") as stream:
        stream.write("## MTGTop8 Duel Commander\n\n")
        for field in (
            "status",
            "dry_run",
            "window_from",
            "window_before",
            "listing_pages",
            "events_found",
            "events_checked",
            "decks_found",
            "deck_attempts",
            "parsed",
            "inserted",
            "updated",
            "unchanged",
            "cards_missing",
            "cards_added",
            "source_requests",
            "resume_since",
            "elapsed_seconds",
            "decks_per_minute",
            "coverage_complete",
        ):
            stream.write(f"- {field}: {report.get(field)}\n")
        if report["cards_not_found"]:
            stream.write(f"\nNames Scryfall did not find: {', '.join(report['cards_not_found'])}\n")
        if report["errors"]:
            stream.write("\nErrors are recorded in the run-report artifact.\n")


def finish_log(report: dict):
    log.info(
        "Finished: %s in %s. %d decks fetched: %d new, %d updated, %d unchanged; %d errors.",
        report["status"],
        duration(report["elapsed_seconds"]),
        report["deck_attempts"],
        report["inserted"],
        report["updated"],
        report["unchanged"],
        len(report["errors"]),
    )
    if report.get("stop_reason"):
        log.warning("Stopped early: %s", report["stop_reason"])
    if report["resume_since"]:
        log.warning("To continue, rerun with --since %s", report["resume_since"])
    for error in report["errors"][:10]:
        log.warning("  %s", ", ".join(f"{k}={v}" for k, v in error.items()))
    if len(report["errors"]) > 10:
        log.warning("  ... %d more errors in the report file", len(report["errors"]) - 10)


def card_step(client, report: dict):
    """Look up and store the cards the saved decks use; its own small request allowance."""
    cards_http = PoliteHTTP({}, 1000, 600)
    updated_since = datetime.now(UTC) - timedelta(days=CARD_SYNC_DAYS)
    try:
        report.update(sync_cards(cards_http, client, updated_since))
    except (BudgetReached, SourceUnavailable, ValueError) as error:
        log.warning("Card lookup stopped: %s. Run `sync-cards` to finish it.", error)
        report["cards_error"] = str(error)
        return cards_http
    try:
        report.update(sync_release_dates(cards_http, client))
    except ValueError as error:
        # Release dates never block an import; `sync-release-dates` finishes them later.
        log.warning("Release dates stopped: %s. Run `sync-release-dates` to finish them.", error)
        report["release_dates_error"] = str(error)
    return cards_http


def validate_scrape_args(args) -> tuple[date, date]:
    apply_limits(args)
    for name in ("max_pages", "max_events", "max_decks", "max_requests", "max_runtime_minutes"):
        if not 1 <= getattr(args, name) <= 10000:
            raise ValueError(f"{name} must be between 1 and 10000")
    if args.lookback_days < 1:
        raise ValueError("Lookback days must be positive")
    if any(identity <= 0 for identity in (args.event_id or [])):
        raise ValueError("Event IDs must be positive")
    today = datetime.now(ZoneInfo(args.timezone)).date()
    since = (
        date.fromisoformat(args.since)
        if args.since
        else today - timedelta(days=args.lookback_days - 1)
    )
    if since > today:
        raise ValueError("The discovery window starts in the future")
    until = date.fromisoformat(args.until) if args.until else today + timedelta(days=1)
    if until <= since:
        raise ValueError("The exclusive end date must be after the start date")
    return since, until


def scrape(
    args, *, http_state: dict | None = None, discovered_events: list[dict] | None = None
) -> dict:
    since, until = validate_scrape_args(args)
    if discovered_events is not None:
        if args.event_id:
            raise ValueError("Saved event discovery cannot be combined with --event-id")
        discovered_events = validate_discovered_events(discovered_events, since, until)
    started = time.monotonic()
    http = PoliteHTTP(
        http_state if http_state is not None else {},
        args.max_requests,
        args.max_runtime_minutes * 60,
    )
    http.cache_dir = args.html_cache
    cards_http = None
    report = {
        "started_at": utc_now(),
        "status": "success",
        "dry_run": args.dry_run,
        "window_from": since.isoformat(),
        "window_before": until.isoformat(),
        "listing_pages": 0,
        "events_found": 0,
        "events_checked": 0,
        "decks_found": 0,
        "deck_attempts": 0,
        "parsed": 0,
        "inserted": 0,
        "updated": 0,
        "unchanged": 0,
        "cards_missing": None,
        "cards_added": 0,
        "cards_not_found": [],
        "discovery_truncated": False,
        "resume_since": None,
        "errors": [],
    }
    scope = (
        "events " + ", ".join(map(str, args.event_id))
        if args.event_id
        else f"{since} up to (not including) {until}"
    )
    log.info(
        "Importing %s%s. Caps: %d decks, %d minutes. Decks are saved %d at a time.",
        scope,
        " as a dry run (no database writes)" if args.dry_run else "",
        args.max_decks,
        args.max_runtime_minutes,
        DECK_BATCH,
    )
    importer = None
    completed = False
    try:
        with nullcontext(None) if args.dry_run else data_client() as client:
            if isinstance(client, psycopg.Connection):
                client.autocommit = True
            importer = Importer(args, http, client, report, since, until)
            try:
                if client is not None:
                    log.info("Checking Supabase access...")
                    # Read-only and small (about 300 rows), so it fails fast without access.
                    # Not missing_cards: it reads every deck and can pass the API's statement
                    # timeout on a cold database, which stopped the 2026-12-15 run before it
                    # crawled anything.
                    rpc(client, "bans_on", {"p_date": date.today().isoformat()})
                http.load_robots()
                log.info(
                    "MTGTop8: robots.txt read; pages are fetched %.0f seconds apart",
                    getattr(http, "mtg_interval", 5),
                )
                if importer.explicit:
                    events = [{"source_event_id": identity} for identity in args.event_id]
                elif discovered_events is not None:
                    events = discovered_events
                    report["discovery_source"] = "saved_inventory"
                    log.info(
                        "Using %d events from the saved inventory; no listing scan", len(events)
                    )
                else:
                    events = discover(
                        http,
                        since,
                        until,
                        args.max_pages,
                        bool(args.since) or args.lookback_days > 14,
                        report,
                    )
                report["events_found"] = len(events)
                if events and not importer.explicit:
                    log.info(
                        "Found %d events from %s to %s; importing oldest first",
                        len(events),
                        events[0]["event_date"],
                        events[-1]["event_date"],
                    )
                elif not events:
                    log.info("No events found in the window")
                for position, item in enumerate(events, 1):
                    importer.current = item.get("event_date")
                    importer.event(position, item["source_event_id"])
                completed = True
            except BudgetReached as error:
                report.update(status="partial", stop_reason=str(error))
            except (SourceUnavailable, ValueError) as error:
                report.update(status="error", stop_reason=str(error))
            finally:
                # Save whatever is waiting, even when a limit, an error, or Ctrl+C stops the run.
                if client is not None:
                    try:
                        importer.flush()
                    except ValueError as error:
                        completed = False
                        log.warning("%s", error)
                        report.update(status="error", stop_reason=str(error))
            if client is not None:
                cards_http = card_step(client, report)
    except KeyboardInterrupt:
        report.update(status="partial", stop_reason="Stopped by user")
        raise
    except Exception as error:
        # Preserve the report without exposing credentials in diagnostics.
        report.update(status="error", stop_reason=f"Unexpected {type(error).__name__}")
        raise
    finally:
        if importer is not None and not importer.explicit and not completed:
            report["resume_since"] = importer.unsaved_since or importer.current
        report["source_requests"] = http.requests + (cards_http.requests if cards_http else 0)
        report["html_cache_hits"] = http.cache_hits
        report["requests_by_host"] = {
            **http.by_host,
            **(cards_http.by_host if cards_http else {}),
        }
        report["ended_at"] = utc_now()
        report["elapsed_seconds"] = round(time.monotonic() - started, 3)
        sent = sum(report[key] for key in ("inserted", "updated", "unchanged"))
        report["decks_per_minute"] = round(sent * 60 / max(report["elapsed_seconds"], 0.001), 2)
        if report["errors"]:
            report["status"] = "error"
        elif report["status"] == "success" and report["discovery_truncated"]:
            report["status"] = "partial"
        report["coverage_complete"] = report["status"] == "success" and not args.dry_run
        write_json(args.report, report)
        summarize(report)
        finish_log(report)
    return report
