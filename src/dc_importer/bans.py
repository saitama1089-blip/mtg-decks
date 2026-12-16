"""Load the Duel Commander ban history from a reviewed CSV, and check it against Scryfall."""

import csv
from collections import Counter
from datetime import date
from pathlib import Path

from .client import rpc
from .logs import log
from .models import card_name

BANS_FILE = Path("supabase/seed/duel_commander_bans.csv")
COLUMNS = [
    "card_name",
    "ban_type",
    "banned_on",
    "unbanned_on",
    "source_url",
    "unban_source_url",
    "notes",
]
BAN_TYPES = {"banned", "banned_as_commander", "banned_as_companion"}


def read_bans(path: Path) -> list[dict]:
    """Rows of the ban file, checked before anything is sent to the database."""
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != COLUMNS:
            raise ValueError(f"{path} must have the columns: {', '.join(COLUMNS)}")
        rows = []
        for line, raw in enumerate(reader, start=2):
            row = {key: (raw[key] or "").strip() or None for key in COLUMNS}
            where = f"{path}, line {line}"
            if not row["card_name"] or card_name(row["card_name"]) != row["card_name"]:
                raise ValueError(f"{where}: use the card's front-face name only")
            if row["ban_type"] not in BAN_TYPES:
                raise ValueError(f"{where}: ban_type must be one of {', '.join(sorted(BAN_TYPES))}")
            try:
                start = date.fromisoformat(row["banned_on"] or "")
                end = date.fromisoformat(row["unbanned_on"]) if row["unbanned_on"] else None
            except ValueError:
                raise ValueError(f"{where}: dates must be YYYY-MM-DD") from None
            if end is not None and end <= start:
                raise ValueError(f"{where}: unbanned_on must be after banned_on")
            rows.append(row)
    periods = {}
    for row in rows:
        periods.setdefault((row["card_name"], row["ban_type"]), []).append(row)
    for (name, kind), group in periods.items():
        group.sort(key=lambda r: r["banned_on"])
        for earlier, later in zip(group, group[1:], strict=False):
            if earlier["unbanned_on"] is None or earlier["unbanned_on"] > later["banned_on"]:
                raise ValueError(f"{path}: {name} has overlapping {kind} periods")
    return rows


def load_bans(client, path: Path = BANS_FILE) -> dict:
    """Send every ban period to upsert_bans; the database decides insert, update, unchanged."""
    rows = read_bans(path)
    log.info("Bans: sending %d ban periods from %s", len(rows), path)
    response = rpc(client, "upsert_bans", {"p_bans": rows})
    if not isinstance(response, dict) or not isinstance(response.get("bans"), list):
        raise ValueError("Supabase returned an invalid upsert_bans response")
    errors = [r for r in response["bans"] if r.get("action") == "error"]
    for error in errors:
        log.warning(
            "  %s (%s from %s) rejected: %s",
            error.get("card_name"),
            error.get("ban_type"),
            error.get("banned_on"),
            error.get("error"),
        )
    log.info(
        "Bans: %d new, %d updated, %d unchanged, %d rejected",
        response["inserted"],
        response["updated"],
        response["unchanged"],
        response["failed"],
    )
    return {
        "bans_sent": len(rows),
        **{key: response[key] for key in ("inserted", "updated", "unchanged", "failed")},
        "errors": errors,
    }


def check_bans(http, client, on: date | None = None) -> dict:
    """Compare the `banned` periods in effect today with Scryfall's Duel Commander legality.

    Scryfall's `banned:duel` is the outright banned list; a difference usually means a
    banlist update the ban file has not recorded yet (or a mistake in it).
    """
    on = on or date.today()
    ours = rpc(client, "bans_on", {"p_date": on.isoformat()})
    if not isinstance(ours, list):
        raise ValueError("Supabase returned an invalid bans_on response")
    stored = {b["card_name"] for b in ours if b["ban_type"] == "banned"}
    scryfall = {card_name(card["name"]) for card in http.search("banned:duel")}
    result = {
        "checked_on": on.isoformat(),
        "banned_here": len(stored),
        "banned_on_scryfall": len(scryfall),
        "only_on_scryfall": sorted(scryfall - stored),
        "only_here": sorted(stored - scryfall),
    }
    result["matches"] = not result["only_on_scryfall"] and not result["only_here"]
    if result["matches"]:
        log.info("Bans: the %d banned cards match Scryfall", len(stored))
    else:
        if result["only_on_scryfall"]:
            log.warning(
                "Bans: Scryfall lists as banned but the ban file does not: %s",
                ", ".join(result["only_on_scryfall"]),
            )
        if result["only_here"]:
            log.warning(
                "Bans: the ban file lists as banned but Scryfall does not: %s",
                ", ".join(result["only_here"]),
            )
    return result


# One call over all history reads every deck and came within the API's statement timeout on
# the live database (6 s warm, over 8 s cold, 2026-12-16); half a year takes about a second.
CHECK_WINDOW_MONTHS = 6
# The first window is open below this date: the data starts in January 2024.
FIRST_CHECK_EDGE = date(2024, 7, 1)


def _month_start(day: date, months: int = 0) -> date:
    years, month = divmod(day.month - 1 + months, 12)
    return date(day.year + years, month + 1, 1)


def check_windows(
    since: date | None, until: date | None, today: date
) -> list[tuple[date | None, date | None]]:
    """[since, until) in consecutive half-year pieces, open at either end when they are, with no
    gap or overlap between pieces."""
    stop = until or today
    edges = []
    edge = _month_start(since, CHECK_WINDOW_MONTHS) if since else FIRST_CHECK_EDGE
    while edge < stop:
        edges.append(edge)
        edge = _month_start(edge, CHECK_WINDOW_MONTHS)
    bounds = [since, *edges, until]
    return list(zip(bounds, bounds[1:], strict=False))


def check_banned_decks(
    client, since: date | None = None, until: date | None = None, today: date | None = None
) -> dict:
    """Decks that used a card banned for its slot on their event date, from the read-only
    `decks_with_banned_cards` RPC, asked half a year at a time. There should be none: each one
    points to a bad source list or an event that played other rules."""
    rows = []
    for start, end in check_windows(since, until, today or date.today()):
        part = rpc(
            client,
            "decks_with_banned_cards",
            {
                "p_since": start.isoformat() if start else None,
                "p_until": end.isoformat() if end else None,
            },
        )
        if not isinstance(part, list):
            raise ValueError("Supabase returned an invalid decks_with_banned_cards response")
        rows.extend(part)
    decks = sorted({row["source_deck_id"] for row in rows})
    result = {
        "since": since.isoformat() if since else None,
        "until": until.isoformat() if until else None,
        "decks": len(decks),
        "clean": not rows,
        "rows": rows,
    }
    if rows:
        # One line per card and slot; every deck, with its link, is in the result's rows.
        counts = Counter((row["card_name"], row["slot"], row["ban_type"]) for row in rows)
        log.warning("Bans: %d decks used a card banned for its slot:", len(decks))
        for (card, slot, ban_type), n in counts.most_common():
            log.warning("  %s as %s (%s): %d", card, slot, ban_type.replace("_", " "), n)
    else:
        log.info("Bans: no deck used a card banned for its slot on its event date")
    return result
