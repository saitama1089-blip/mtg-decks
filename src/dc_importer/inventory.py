"""Persist one checked event inventory, including a checkpoint after every listing page."""

import hashlib
import json
import time
from pathlib import Path
from urllib.parse import urlparse

from .http import BudgetReached, PoliteHTTP, SourceUnavailable, utc_now
from .logs import log
from .mtgtop8 import INDEX, source_link
from .scraper import discover, validate_discovered_events, validate_scrape_args, write_json


def events_fingerprint(events: list[dict]) -> str:
    encoded = json.dumps(events, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def read_inventory(path: Path, identity: dict, since, until) -> dict | None:
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(saved, dict) or any(saved.get(k) != v for k, v in identity.items()):
            return None
        saved["events"] = validate_discovered_events(saved["events"], since, until)
        seen = saved["seen_urls"]
        pages = saved["listing_pages"]
        complete = saved["discovery_complete"]
        next_url = saved["next_url"]
        if (
            not isinstance(seen, list)
            or any(not isinstance(url, str) for url in seen)
            or len(set(seen)) != len(seen)
            or type(pages) is not int
            or pages != len(seen)
            or type(complete) is not bool
            or (complete and (not seen or next_url is not None))
            or (not complete and (not isinstance(next_url, str) or next_url in seen))
        ):
            return None
        for url in [*seen, *([next_url] if next_url is not None else [])]:
            checked, query = source_link(url, INDEX)
            if urlparse(checked).path not in {"/format", "/format.php"} or query.get("f") != [
                "EDH"
            ]:
                return None
        if saved.get("events_found") != len(saved["events"]):
            return None
        if saved.get("discovery_truncated") is not (not complete):
            return None
        return saved
    except (OSError, ValueError, KeyError, TypeError):
        return None


def prepare_inventory(args, http_state: dict, path: Path, report: dict) -> list[dict]:
    since, until = validate_scrape_args(args)
    identity = {
        "inventory_version": 1,
        "source": "mtgtop8",
        "format": "duel_commander",
        "window_from": since.isoformat(),
        "window_before": until.isoformat(),
    }
    saved = None if args.refresh_events else read_inventory(path, identity, since, until)
    if saved is None:
        if path.exists() and not args.refresh_events:
            log.warning("Event inventory does not match or is damaged; rebuilding %s", path)
        saved = {
            **identity,
            "created_at": utc_now(),
            "events": [],
            "events_found": 0,
            "seen_urls": [],
            "listing_pages": 0,
            "listing_year": None,
            "next_url": INDEX,
            "discovery_complete": False,
            "discovery_truncated": True,
        }
    report.update(
        status="running",
        inventory_file=str(path),
        listing_pages=saved["listing_pages"],
        events_found=len(saved["events"]),
        discovery_complete=saved["discovery_complete"],
        reused=saved["discovery_complete"],
        source_requests=0,
        html_cache_hits=0,
    )
    if saved["discovery_complete"]:
        report["status"] = "success"
        log.info("Reusing saved event inventory: %d events from %s", len(saved["events"]), path)
        return saved["events"]

    started = time.monotonic()
    http = PoliteHTTP(http_state, args.max_requests, args.max_runtime_minutes * 60)
    http.cache_dir = args.html_cache
    write_json(path, saved)
    try:
        http.load_robots()
        events = discover(
            http,
            since,
            until,
            args.max_pages,
            True,
            report,
            checkpoint=saved,
            save_checkpoint=lambda: write_json(path, saved),
        )
        if report["discovery_truncated"]:
            raise BudgetReached(
                f"Discovery reached the {args.max_pages}-page cap; increase --max-pages to continue"
            )
        checked = validate_discovered_events(events, since, until)
        report.update(status="success", discovery_complete=True)
        return checked
    except BudgetReached as error:
        report.update(status="partial", stop_reason=str(error))
        raise
    except (SourceUnavailable, ValueError) as error:
        report.update(status="error", stop_reason=str(error))
        raise
    except KeyboardInterrupt:
        report.update(status="partial", stop_reason="Stopped by user")
        raise
    except Exception as error:
        report.update(status="error", stop_reason=f"Unexpected {type(error).__name__}")
        raise
    finally:
        report["source_requests"] = http.requests
        report["html_cache_hits"] = http.cache_hits
        report["elapsed_seconds"] = round(time.monotonic() - started, 3)
