"""Run one bounded import per calendar month, retaining reports for safe restarts."""

import json
import time
from copy import copy
from datetime import date
from pathlib import Path

from .http import BudgetReached, SourceUnavailable, utc_now
from .inventory import events_fingerprint, prepare_inventory
from .logs import duration, log
from .scraper import scrape, validate_scrape_args, write_json

COUNTERS = ("inserted", "updated", "unchanged", "deck_attempts", "cards_added", "source_requests")


def month_windows(since: date, until: date):
    while since < until:
        following = date(since.year + since.month // 12, since.month % 12 + 1, 1)
        end = min(following, until)
        yield since, end
        since = end


def read_report(path: Path) -> dict:
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return result if isinstance(result, dict) else {}


def month_complete(report: dict) -> bool:
    return (
        report.get("status") == "success"
        and report.get("coverage_complete") is True
        and report.get("dry_run") is False
        and not report.get("errors")
        and not report.get("discovery_truncated")
        and not report.get("cards_error")
        and (
            "inventory_event_count" not in report
            or report.get("events_found") == report["inventory_event_count"]
        )
    )


def update_summary(report: dict, started: float):
    months = report["months"]
    report["months_completed"] = sum(month_complete(month) for month in months)
    report["months_skipped"] = sum(month["skipped"] for month in months)
    report["errors"] = [
        {**error, "month": month["month"]} for month in months for error in month.get("errors", [])
    ]
    report["cards_errors"] = [
        {"month": month["month"], "error": month["cards_error"]}
        for month in months
        if month.get("cards_error")
    ]
    report["cards_not_found"] = sorted(
        {name for month in months for name in month.get("cards_not_found", [])}
    )
    for counter in COUNTERS:
        report[counter] = sum(month.get(counter, 0) for month in months if not month["skipped"])
    discovery = report["discovery"]
    report["source_requests"] += discovery.get("source_requests", 0)
    if (
        discovery["status"] == "error"
        or any(month["status"] == "error" for month in months)
        or report["cards_errors"]
    ):
        report["status"] = "error"
    elif (
        len(months) == report["months_total"]
        and discovery.get("discovery_complete")
        and all(month["status"] == "success" for month in months)
        and (report["dry_run"] or report["months_completed"] == report["months_total"])
    ):
        report["status"] = "success"
    else:
        report["status"] = "partial"
    report["coverage_complete"] = (
        report["months_completed"] == report["months_total"]
        and discovery.get("discovery_complete") is True
        and not report["dry_run"]
    )
    report["events_covered"] = sum(
        month.get("inventory_event_count", 0) for month in months if month_complete(month)
    )
    report["coverage_complete"] = report["coverage_complete"] and report[
        "events_covered"
    ] == discovery.get("events_found")
    report["elapsed_seconds"] = round(time.monotonic() - started, 3)
    report["updated_at"] = utc_now()


def scrape_monthly(args) -> dict:
    if not args.since or not args.until:
        raise ValueError("--monthly requires both --since and --until")
    if args.event_id:
        raise ValueError("--monthly cannot be combined with --event-id")
    args = copy(args)
    args.full_window = True
    if args.max_runtime_minutes is None:
        args.max_runtime_minutes = 180
    since, until = validate_scrape_args(args)
    windows = list(month_windows(since, until))
    suffix = "-months-preview" if args.dry_run else "-months"
    report_dir = args.report.parent / (args.report.stem + suffix)
    inventory_file = args.report.parent / (args.report.stem + "-events.json")
    started = time.monotonic()
    summary = {
        "mode": "monthly",
        "started_at": utc_now(),
        "dry_run": args.dry_run,
        "window_from": since.isoformat(),
        "window_before": until.isoformat(),
        "months_total": len(windows),
        "months": [],
        "phase": "discovery",
        "discovery": {"status": "pending", "discovery_complete": False},
        "inventory_file": str(inventory_file),
    }
    # Keep host spacing, robots crawl delays, and rate-limit cooldowns across months.
    http_state: dict = {}
    log.info("Monthly import: %d months, %s up to (not including) %s", len(windows), since, until)
    try:
        update_summary(summary, started)
        write_json(args.report, summary)
        try:
            events = prepare_inventory(args, http_state, inventory_file, summary["discovery"])
        except (BudgetReached, SourceUnavailable, ValueError) as error:
            summary["stop_reason"] = str(error)
            log.warning("Discovery stopped; no monthly imports started: %s", error)
            return summary
        buckets = {start.strftime("%Y-%m"): [] for start, _ in windows}
        for event in events:
            buckets[event["event_date"][:7]].append(event)
        summary["events_by_month"] = {label: len(batch) for label, batch in buckets.items()}
        if sum(summary["events_by_month"].values()) != len(events):
            raise ValueError("Monthly event counts do not match the discovered inventory")
        summary["phase"] = "importing"
        log.info(
            "Event inventory ready: %d unique events; %s",
            len(events),
            ", ".join(f"{label}: {len(batch)}" for label, batch in buckets.items()),
        )
        for number, (month_since, month_until) in enumerate(windows, 1):
            label = month_since.strftime("%Y-%m")
            batch = buckets[label]
            fingerprint = events_fingerprint(batch)
            month_args = copy(args)
            month_args.monthly = False
            month_args.since = month_since.isoformat()
            month_args.until = month_until.isoformat()
            month_args.report = report_dir / f"{label}.json"
            previous = read_report(month_args.report)
            skipped = (
                not args.dry_run
                and month_complete(previous)
                and previous.get("window_from") == month_args.since
                and previous.get("window_before") == month_args.until
                and previous.get("inventory_fingerprint") == fingerprint
                and previous.get("inventory_event_count") == len(batch)
            )
            entry = {
                "month": label,
                "report_file": str(month_args.report),
                "skipped": skipped,
                "status": "running",
                "inventory_event_count": len(batch),
                "inventory_fingerprint": fingerprint,
            }
            summary["months"].append(entry)
            if skipped:
                entry.update(previous)
                log.info("[month %d/%d] %s already complete; skipped", number, len(windows), label)
                continue
            log.info(
                "[month %d/%d] Importing %s: %d events (%s up to, not including, %s)",
                number,
                len(windows),
                month_since.strftime("%B %Y"),
                len(batch),
                month_args.since,
                month_args.until,
            )
            update_summary(summary, started)
            write_json(args.report, summary)
            try:
                result = scrape(month_args, http_state=http_state, discovered_events=batch)
            except KeyboardInterrupt:
                entry.update(read_report(month_args.report))
                entry.update(status="partial", stop_reason="Stopped by user")
                raise
            except Exception as error:
                entry.update(status="error", stop_reason=f"Unexpected {type(error).__name__}")
                raise
            result.update(inventory_fingerprint=fingerprint, inventory_event_count=len(batch))
            write_json(month_args.report, result)
            entry.update(result)
            update_summary(summary, started)
            write_json(args.report, summary)
            # Row errors stay in the report while later months can still be imported.
            # Limits, discovery gaps, or upstream failures stop the sequence for a restart.
            if (
                result.get("stop_reason")
                or result.get("discovery_truncated")
                or (result["status"] == "partial")
            ):
                log.warning("Monthly import stopped at %s; rerun the same command to retry", label)
                break
    finally:
        update_summary(summary, started)
        summary["phase"] = "complete" if summary["status"] == "success" else "stopped"
        summary["ended_at"] = utc_now()
        write_json(args.report, summary)
        log.info(
            "Monthly import %s in %s: %d/%d months complete, %d skipped. Report: %s",
            summary["status"],
            duration(summary["elapsed_seconds"]),
            summary["months_completed"],
            len(windows),
            summary["months_skipped"],
            args.report,
        )
    return summary
