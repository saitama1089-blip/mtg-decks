import json
from unittest.mock import Mock

import pytest

from dc_importer.__main__ import main, parser, run
from dc_importer.http import Page, SourceUnavailable
from dc_importer.monthly import scrape_monthly
from dc_importer.mtgtop8 import INDEX
from dc_importer.scraper import write_json


@pytest.fixture
def monthly(tmp_path, monkeypatch):
    calls = []
    overrides = {}
    discovery_calls = []

    def listing(numbers, next_url=None):
        rows = "".join(
            f'<tr class="hover_tr"><td><a href="event?e={n}&f=EDH">Event {n}</a></td>'
            f"<td>15/{n:02d}/25</td></tr>"
            for n in numbers
        )
        link = f'<a href="{next_url}">Next</a>' if next_url else ""
        return (
            '<title>Duel Commander events</title><table class="Stable">' + rows + "</table>" + link
        )

    year_url = INDEX + "&meta=901"
    final_url = year_url + "&cp=2"

    class InventoryHTTP:
        pages = {
            INDEX: '<title>Duel Commander events</title><table class="Stable">'
            '<tr class="hover_tr"><td><a href="event?e=99&f=EDH">Recent</a></td>'
            "<td>22/11/26</td></tr></table>"
            f'<a href="{year_url}">All 2025 Decks</a>',
            year_url: listing(range(12, 6, -1), final_url),
            final_url: listing(range(6, 0, -1)),
        }

        def __init__(self, state, max_requests, max_seconds):
            self.requests = 0
            self.cache_hits = 0

        def load_robots(self):
            self.requests += 1

        def page(self, url):
            discovery_calls.append(url)
            self.requests += 1
            if url == final_url and overrides.get("listing_error"):
                raise overrides["listing_error"]
            return Page(self.pages[url], url)

    def scrape(args, *, http_state, discovered_events):
        calls.append((args, http_state))
        result = {
            "window_from": args.since,
            "window_before": args.until,
            "status": "success",
            "coverage_complete": not args.dry_run,
            "dry_run": args.dry_run,
            "inserted": 4 if not args.dry_run else 0,
            "events_found": len(discovered_events),
            "errors": [],
            "discovery_truncated": False,
        }
        result.update(overrides.get(args.since, {}))
        write_json(args.report, result)
        return result

    monkeypatch.setattr("dc_importer.monthly.scrape", scrape)
    monkeypatch.setattr("dc_importer.inventory.PoliteHTTP", InventoryHTTP)
    args = parser().parse_args(
        [
            "scrape",
            "--monthly",
            "--since",
            "2025-01-01",
            "--until",
            "2026-01-01",
            "--report",
            str(tmp_path / "2025.json"),
        ]
    )
    return args, calls, overrides, discovery_calls


def test_one_command_imports_twelve_nonoverlapping_months_and_skips_them_on_restart(monthly):
    args, calls, _, discovery_calls = monthly
    first = run(args)
    assert first["status"] == "success" and first["coverage_complete"]
    assert first["months_completed"] == 12 and first["inserted"] == 48
    assert len(calls) == 12
    assert len(discovery_calls) == 3  # One year scan shared by all twelve imports.
    assert first["events_by_month"] == {f"2025-{n:02d}": 1 for n in range(1, 13)}
    assert first["events_covered"] == first["discovery"]["events_found"] == 12
    for number, (month, state) in enumerate(calls, 1):
        assert month.since == f"2025-{number:02d}-01"
        assert month.until == (f"2025-{number + 1:02d}-01" if number < 12 else "2026-01-01")
        assert state is calls[0][1]
        assert month.max_decks == 10000 and month.max_pages == 500
        assert month.max_runtime_minutes == 180
        assert month.report.exists()
    again = run(args)
    assert len(calls) == 12  # No source or database calls for completed months.
    assert len(discovery_calls) == 3 and again["discovery"]["reused"]
    assert again["source_requests"] == 0
    assert again["coverage_complete"] and again["months_skipped"] == 12
    assert again["inserted"] == 0
    assert json.loads(args.report.read_text())["months_completed"] == 12


def test_limit_stops_at_month_and_restart_retries_whole_unfinished_month(monthly):
    args, calls, overrides, discovery_calls = monthly
    overrides["2025-02-01"] = {
        "status": "partial",
        "coverage_complete": False,
        "stop_reason": "Runtime budget reached",
        "resume_since": "2025-02-15",
    }
    stopped = scrape_monthly(args)
    assert stopped["status"] == "partial" and not stopped["coverage_complete"]
    assert stopped["months_completed"] == 1 and len(calls) == 2
    overrides.clear()
    resumed = scrape_monthly(args)
    assert resumed["coverage_complete"] and resumed["months_skipped"] == 1
    assert len(calls) == 13 and calls[2][0].since == "2025-02-01"
    assert len(discovery_calls) == 3  # A month retry reuses completed discovery.


def test_bad_source_rows_are_reported_while_remaining_months_are_imported(monthly):
    args, calls, overrides, _ = monthly
    overrides["2025-01-01"] = {
        "status": "error",
        "coverage_complete": False,
        "errors": [{"event_id": 123, "error": "Incomplete deck"}],
    }
    result = scrape_monthly(args)
    assert len(calls) == 12 and result["months_completed"] == 11
    assert result["status"] == "error" and not result["coverage_complete"]
    assert result["errors"] == [{"month": "2025-01", "event_id": 123, "error": "Incomplete deck"}]
    overrides.clear()
    retried = scrape_monthly(args)
    assert retried["coverage_complete"] and retried["months_skipped"] == 11
    assert len(calls) == 13 and calls[-1][0].since == "2025-01-01"


@pytest.mark.parametrize(
    "failure",
    [
        {"status": "error", "stop_reason": "Source returned HTTP 429"},
        {"status": "partial", "discovery_truncated": True},
    ],
)
def test_source_failure_or_incomplete_discovery_stops_later_months(monthly, failure):
    args, calls, overrides, _ = monthly
    overrides["2025-01-01"] = {**failure, "coverage_complete": False}
    result = scrape_monthly(args)
    assert len(calls) == 1 and not result["coverage_complete"]


def test_failed_card_step_is_retained_and_retried(monthly):
    args, calls, overrides, _ = monthly
    overrides["2025-01-01"] = {"cards_error": "Scryfall unavailable"}
    result = scrape_monthly(args)
    assert len(calls) == 12 and result["months_completed"] == 11
    assert result["status"] == "error" and not result["coverage_complete"]
    assert result["cards_errors"] == [{"month": "2025-01", "error": "Scryfall unavailable"}]
    overrides.clear()
    assert scrape_monthly(args)["coverage_complete"]
    assert len(calls) == 13


def test_preview_preserves_import_reports_and_never_counts_as_completed(monthly):
    args, calls, _, discovery_calls = monthly
    scrape_monthly(args)
    original = calls[0][0].report.read_bytes()
    args.dry_run = True
    preview = scrape_monthly(args)
    assert preview["status"] == "success" and not preview["coverage_complete"]
    assert preview["months_completed"] == 0 and preview["months_skipped"] == 0
    assert len(calls) == 24 and all(call[0].dry_run for call in calls[12:])
    assert calls[0][0].report.read_bytes() == original
    assert calls[12][0].report.parent != calls[0][0].report.parent
    assert len(discovery_calls) == 3  # Discovery metadata can be shared with previews.


def test_changed_window_and_damaged_reports_are_not_skipped(monthly):
    args, calls, _, _ = monthly
    scrape_monthly(args)
    args.since = "2025-01-15"
    calls[1][0].report.write_text("interrupted JSON", encoding="utf-8")
    result = scrape_monthly(args)
    assert result["coverage_complete"] and result["months_skipped"] == 10
    assert calls[12][0].since == "2025-01-15"
    assert calls[13][0].since == "2025-02-01"


def test_interrupt_keeps_overall_and_month_reports(monthly, monkeypatch):
    args, calls, _, _ = monthly

    def interrupted(month_args, **kwargs):
        write_json(month_args.report, {"status": "partial", "resume_since": "2025-01-15"})
        raise KeyboardInterrupt

    monkeypatch.setattr("dc_importer.monthly.scrape", interrupted)
    with pytest.raises(KeyboardInterrupt):
        scrape_monthly(args)
    report = json.loads(args.report.read_text())
    assert report["status"] == "partial" and not report["coverage_complete"]
    assert report["months"][0]["resume_since"] == "2025-01-15"
    assert not calls


@pytest.mark.parametrize(
    "change",
    [
        {"since": None},
        {"until": None},
        {"event_id": [123]},
        {"until": "2025-01-01"},
        {"max_runtime_minutes": 0},
    ],
)
def test_invalid_monthly_arguments_fail_before_requests_or_report_writes(monthly, change):
    args, calls, _, discovery_calls = monthly
    for key, value in change.items():
        setattr(args, key, value)
    with pytest.raises(ValueError):
        scrape_monthly(args)
    assert not calls and not args.report.exists()
    assert not discovery_calls


def test_discovery_limit_saves_next_page_and_resumes_without_rescanning(monthly):
    args, calls, _, discovery_calls = monthly
    args.max_pages = 2
    stopped = scrape_monthly(args)
    assert stopped["status"] == "partial" and not stopped["coverage_complete"]
    assert not calls and len(discovery_calls) == 2
    inventory = json.loads((args.report.parent / "2025-events.json").read_text())
    assert len(inventory["events"]) == 6 and not inventory["discovery_complete"]
    assert inventory["next_url"].endswith("cp=2")
    args.max_pages = 10
    resumed = scrape_monthly(args)
    assert resumed["coverage_complete"] and len(calls) == 12
    assert len(discovery_calls) == 3 and discovery_calls[-1].endswith("cp=2")


def test_discovery_failure_prevents_importing_partial_inventory_and_can_resume(monthly):
    args, calls, overrides, discovery_calls = monthly
    overrides["listing_error"] = SourceUnavailable("Source returned HTTP 429")
    result = scrape_monthly(args)
    assert result["status"] == "error" and not result["coverage_complete"]
    assert not calls and result["discovery"]["events_found"] == 6
    overrides.clear()
    resumed = scrape_monthly(args)
    assert resumed["coverage_complete"] and len(calls) == 12
    assert len(discovery_calls) == 4 and discovery_calls[-1].endswith("cp=2")


def test_refresh_rechecks_discovery_but_skips_unchanged_complete_months(monthly):
    args, calls, _, discovery_calls = monthly
    scrape_monthly(args)
    args.refresh_events = True
    result = scrape_monthly(args)
    assert len(discovery_calls) == 6 and len(calls) == 12
    assert result["coverage_complete"] and result["months_skipped"] == 12


def test_refresh_with_new_event_only_reimports_affected_month(monthly, monkeypatch):
    args, calls, _, discovery_calls = monthly
    scrape_monthly(args)
    from dc_importer.inventory import PoliteHTTP

    pages = PoliteHTTP.pages.copy()
    last_url = discovery_calls[-1]
    pages[last_url] = pages[last_url].replace(
        "</table>",
        '<tr class="hover_tr"><td><a href="event?e=100&f=EDH">Late event</a></td>'
        "<td>31/01/25</td></tr></table>",
    )
    monkeypatch.setattr(PoliteHTTP, "pages", pages)
    args.refresh_events = True
    result = scrape_monthly(args)
    assert result["coverage_complete"] and result["months_skipped"] == 11
    assert len(calls) == 13 and calls[-1][0].since == "2025-01-01"
    assert result["events_by_month"]["2025-01"] == 2 and result["events_covered"] == 13


def test_event_repeated_across_listing_pages_is_imported_once(monthly, monkeypatch):
    args, calls, _, _ = monthly
    from dc_importer.inventory import PoliteHTTP

    pages = PoliteHTTP.pages.copy()
    last_url = INDEX + "&meta=901&cp=2"
    pages[last_url] = pages[last_url].replace(
        "</table>",
        '<tr class="hover_tr"><td><a href="event?e=12&f=EDH">Event 12</a></td>'
        "<td>15/12/25</td></tr></table>",
    )
    monkeypatch.setattr(PoliteHTTP, "pages", pages)
    result = scrape_monthly(args)
    assert result["coverage_complete"] and len(calls) == 12
    assert result["events_covered"] == result["discovery"]["events_found"] == 12
    assert result["events_by_month"]["2025-12"] == 1


def test_interrupt_during_discovery_keeps_checkpoint_for_same_command(monthly):
    args, calls, overrides, discovery_calls = monthly
    overrides["listing_error"] = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        scrape_monthly(args)
    report = json.loads(args.report.read_text())
    assert report["status"] == "partial" and not report["coverage_complete"]
    assert not calls and report["discovery"]["events_found"] == 6
    overrides.clear()
    assert scrape_monthly(args)["coverage_complete"]
    assert len(discovery_calls) == 4 and discovery_calls[-1].endswith("cp=2")


@pytest.mark.parametrize("damage", ["bad_json", "outside_year", "duplicate_id", "missing_page"])
def test_damaged_inventory_is_rebuilt_instead_of_trusted(monthly, damage):
    args, calls, _, discovery_calls = monthly
    scrape_monthly(args)
    path = args.report.parent / "2025-events.json"
    saved = json.loads(path.read_text())
    if damage == "outside_year":
        saved["events"][0]["event_date"] = "2026-01-01"
    elif damage == "duplicate_id":
        saved["events"].append(saved["events"][0])
    elif damage == "missing_page":
        saved["discovery_complete"] = False
        saved["next_url"] = None
    path.write_text("broken JSON" if damage == "bad_json" else json.dumps(saved), encoding="utf-8")
    result = scrape_monthly(args)
    assert result["coverage_complete"] and len(discovery_calls) == 6
    assert len(calls) == 12  # Valid completed months still match the rebuilt inventory.


def test_log_distinguishes_year_discovery_from_current_month(monthly, caplog, monkeypatch):
    args, _, _, _ = monthly
    monkeypatch.setattr("dc_importer.logs.log.propagate", True)
    with caplog.at_level("INFO", logger="dc_importer"):
        scrape_monthly(args)
    assert "Discovering 2025: page" in caplog.text
    assert "12 unique events collected" in caplog.text
    assert "Importing January 2025: 1 events" in caplog.text


def test_monthly_cli_returns_failure_for_incomplete_import(monkeypatch):
    monkeypatch.setattr("sys.argv", ["dc-data", "scrape", "--monthly"])
    monkeypatch.setattr("dc_importer.__main__.run", Mock(return_value={"status": "partial"}))
    assert main() == 1
