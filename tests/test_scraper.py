import json
import logging
import re
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import parse_qs, urlparse

import pytest
from bs4 import BeautifulSoup

from dc_importer.__main__ import parser
from dc_importer.catalog import sync_cards
from dc_importer.http import BudgetReached, Page
from dc_importer.mtgtop8 import INDEX
from dc_importer.scraper import CARD_SYNC_DAYS, apply_limits, discover, scrape

SAMPLE = (Path(__file__).parent / "fixtures/mtgtop8/single.html").read_text(encoding="utf-8")
EVENT = ("--event-id", "94041")
ARCHIVE = INDEX + "&meta=56"
OCTOBER = ("--since", "2026-10-01", "--until", "2026-11-01")
RELEASED = "2020-01-01"


def test_full_window_honors_explicit_execution_limits():
    args = parser().parse_args(
        [
            "scrape",
            "--since",
            "2026-10-01",
            "--until",
            "2026-11-01",
            "--full-window",
            "--max-decks",
            "10",
            "--max-requests",
            "30",
        ]
    )
    apply_limits(args)
    assert args.max_decks == 10 and args.max_requests == 30
    assert args.max_runtime_minutes == 90 and args.max_pages == 500


class FakeHTTP:
    not_on_scryfall: set = set()

    def __init__(self, state, max_requests=150, max_seconds=900):
        self.requests = 0
        self.max_requests = max_requests
        self.by_host = {}
        self.cache_hits = 0

    def check_budget(self):
        if self.requests >= self.max_requests:
            raise BudgetReached("Test request budget")

    def count(self):
        self.check_budget()
        self.requests += 1

    def load_robots(self):
        self.count()

    def page(self, url):
        """Serve the four-deck fixture for any event ID, with the requested deck selected."""
        self.count()
        query = parse_qs(urlparse(url).query)
        deck = query.get("d", ["914043"])[0]
        soup = BeautifulSoup(SAMPLE, "html.parser")
        for row in soup.select(".chosen_tr,.hover_tr"):
            if not row.select_one("a.player"):
                continue
            link = row.select_one("a[href*='&d=']")
            row["class"] = ["chosen_tr" if f"d={deck}&" in link["href"] else "hover_tr"]
        return Page(str(soup).replace("e=94041", f"e={query['e'][0]}"), url)

    def collection(self, names):
        self.count()
        assert len(names) <= 75
        return {"data": [{"name": name} for name in names if name not in self.not_on_scryfall]}

    def named(self, name):
        self.count()
        return None if name in self.not_on_scryfall else {"name": name}

    def search(self, query, **options):
        """Exact-name searches: every named card, first printed on one fixed day."""
        self.count()
        names = [name.replace('\\"', '"') for name in re.findall(r'!"((?:[^"\\]|\\.)*)"', query)]
        return [
            {"name": name, "released_at": RELEASED}
            for name in names
            if name not in self.not_on_scryfall
        ]


def source(listing_html, dates):
    """A FakeHTTP whose listing is `listing_html` and whose event pages use `dates`."""

    class SourceHTTP(FakeHTTP):
        def page(self, url):
            if "/format" in url:
                self.count()
                return Page(listing_html, url)
            page = super().page(url)
            when = dates[int(parse_qs(urlparse(url).query)["e"][0])]
            return Page(page.text.replace("17/11/26", when), url)

    return SourceHTTP


class FakeDatabase:
    """The RPCs the importer uses, with the same insert/update/unchanged decisions."""

    def __init__(self):
        self.decks = {}
        self.cards = []
        self.calls = []
        self.reject = set()  # source_deck_ids the "database" refuses
        self.down = False  # upsert_decks fails as if Supabase were unreachable

    def rpc(self, function, arguments):
        self.calls.append((function, arguments))
        if function == "bans_on":
            return []
        if function == "missing_cards":
            used = set()
            for row in self.decks.values():
                used.update(card["name"] for card in row["cards"])
                named = (row["main_commander"], row["secondary_commander"], row["companion"])
                used.update(filter(None, named))
            return sorted(used - {card["name"] for card in self.cards})
        if function == "cards_without_release_date":
            return sorted(card["name"] for card in self.cards if not card.get("first_released_on"))
        if function == "set_release_dates":
            dates = {row["name"]: row["first_released_on"] for row in arguments["p_dates"]}
            for card in self.cards:
                card["first_released_on"] = dates.get(card["name"], card.get("first_released_on"))
            return {"updated": len(dates), "unchanged": 0, "missing": 0}
        if function == "upsert_cards":
            known = {card["name"] for card in self.cards}
            new = [card for card in arguments["p_cards"] if card["name"] not in known]
            self.cards.extend(new)
            return {"inserted": len(new), "updated": 0, "unchanged": 0}
        if function == "upsert_decks":
            if self.down:
                raise ValueError("Could not reach the dedicated Supabase REST endpoint")
            results = []
            for row in arguments["p_decks"]:
                identity = row["source_deck_id"]
                if identity in self.reject:
                    results.append(
                        {"source_deck_id": identity, "action": "error", "error": "Bad list"}
                    )
                    continue
                action = (
                    "unchanged"
                    if self.decks.get(identity) == row
                    else ("updated" if identity in self.decks else "inserted")
                )
                self.decks[identity] = row
                results.append({"source_deck_id": identity, "action": action})
            return {"decks": results}
        raise AssertionError(f"Unexpected RPC {function}")


@pytest.fixture
def runner(tmp_path, monkeypatch):
    database = FakeDatabase()

    @contextmanager
    def client():
        yield database

    monkeypatch.setattr("dc_importer.scraper.data_client", client)
    monkeypatch.setattr("dc_importer.scraper.PoliteHTTP", FakeHTTP)
    monkeypatch.setattr(FakeHTTP, "not_on_scryfall", set())

    def run(*extra):
        args = parser().parse_args(["scrape", "--report", str(tmp_path / "report.json"), *extra])
        return scrape(args)

    return run, database, tmp_path


def saves(database):
    return [len(args["p_decks"]) for name, args in database.calls if name == "upsert_decks"]


def two_october_events(monkeypatch):
    listing_html = listing(
        [(94042, "31/10/26"), (94041, "30/10/26"), (1, "30/09/26")], archive_url=ARCHIVE
    )
    dates = {94041: "30/10/26", 94042: "31/10/26"}
    monkeypatch.setattr("dc_importer.scraper.PoliteHTTP", source(listing_html, dates))


def test_decks_are_saved_first_then_their_missing_cards(runner):
    run, database, _ = runner
    first = run(*EVENT)
    assert first["status"] == "success" and first["coverage_complete"]
    assert first["inserted"] == 4 and first["decks_found"] == 4
    order = [name for name, _ in database.calls]
    assert order == [
        "bans_on",
        "upsert_decks",
        "missing_cards",
        "upsert_cards",
        "cards_without_release_date",
        "set_release_dates",
    ]
    # The card step asks only about decks saved or changed in the last CARD_SYNC_DAYS days.
    asked = [arguments for name, arguments in database.calls if name == "missing_cards"][-1]
    since = datetime.fromisoformat(asked["p_updated_since"])
    expected = datetime.now(UTC) - timedelta(days=CARD_SYNC_DAYS)
    assert abs(since - expected) < timedelta(minutes=5)
    assert first["cards_missing"] == first["cards_added"] > 0
    assert first["release_dates_added"] == first["cards_added"]
    assert {card["first_released_on"] for card in database.cards} == {RELEASED}
    assert database.rpc("missing_cards", {}) == []
    again = run(*EVENT)
    assert again["unchanged"] == 4 and again["deck_attempts"] == 4
    assert again["cards_missing"] == 0 and again["cards_added"] == 0
    assert again["source_requests"] == 5  # robots + event page + three decks; no Scryfall
    row = database.decks[914043]
    assert row["main_commander"] and row["event_name"] and len(row["cards"]) > 1
    assert sum(card["qty"] for card in row["cards"]) + 1 + bool(row["secondary_commander"]) == 100


def test_decks_are_saved_in_batches_across_events(runner, monkeypatch):
    run, database, _ = runner
    two_october_events(monkeypatch)
    monkeypatch.setattr("dc_importer.scraper.DECK_BATCH", 3)
    result = run(*OCTOBER)
    assert result["status"] == "success" and result["deck_attempts"] == 8
    assert saves(database) == [3, 3, 2]
    monkeypatch.setattr("dc_importer.scraper.DECK_BATCH", 100)
    run(*OCTOBER)
    assert saves(database)[-1] == 8  # One call for both events.


def test_stopped_window_saves_what_it_fetched_and_reports_where_to_resume(runner, monkeypatch):
    run, database, _ = runner
    two_october_events(monkeypatch)
    stopped = run(*OCTOBER, "--max-decks", "6")
    assert stopped["status"] == "partial" and "Deck cap" in stopped["stop_reason"]
    assert stopped["deck_attempts"] == 6
    assert saves(database) == [6]  # The decks fetched before the cap are still saved.
    assert stopped["cards_added"] > 0  # And their cards are still stored.
    assert stopped["resume_since"] == "2026-10-31"  # The event that was cut short.
    resumed = run("--since", stopped["resume_since"], "--until", "2026-11-01")
    assert resumed["status"] == "success" and resumed["resume_since"] is None
    assert resumed["events_found"] == 1 and resumed["deck_attempts"] == 4


def test_failed_save_resumes_from_the_oldest_unsaved_event(runner, monkeypatch):
    run, database, _ = runner
    two_october_events(monkeypatch)
    database.down = True
    result = run(*OCTOBER)
    assert result["status"] == "error" and "Saving 8 decks failed" in result["stop_reason"]
    assert result["resume_since"] == "2026-10-30"
    assert not database.decks


def test_progress_is_logged_for_each_event_and_deck(runner, caplog, monkeypatch):
    run, _, _ = runner
    with caplog.at_level(logging.INFO, logger="dc_importer"):
        run(*EVENT)
    lines = caplog.messages
    assert any(line.startswith("[event 1/1]") and "4 decks" in line for line in lines)
    decks = [line for line in lines if line.startswith("  deck ")]
    assert len(decks) == 4 and all("ready" in line for line in decks)
    assert "Saved 4 decks: 4 new, 0 updated, 0 unchanged" in lines
    assert any(line.startswith("Cards: stored") for line in lines)
    assert any(line.startswith("Finished: success") for line in lines)
    caplog.clear()
    listing_html = listing([(94041, "30/10/26"), (1, "30/09/26")], archive_url=ARCHIVE)
    monkeypatch.setattr("dc_importer.scraper.PoliteHTTP", source(listing_html, {94041: "30/10/26"}))
    with caplog.at_level(logging.INFO, logger="dc_importer"):
        run(*OCTOBER, "--max-decks", "2")
    assert "To continue, rerun with --since 2026-10-30" in caplog.messages


def test_request_budget_stops_and_dry_run_never_writes(runner):
    run, database, tmp_path = runner
    limited = run(*EVENT, "--max-requests", "2")
    assert limited["status"] == "partial" and limited["parsed"] == 0
    assert not database.decks
    preview = run(*EVENT, "--dry-run")
    assert preview["parsed"] == 4 and preview["inserted"] == 0
    assert not preview["coverage_complete"]
    assert not database.decks and not database.cards
    assert run(*EVENT, "--max-decks", "1")["inserted"] == 1
    assert json.loads((tmp_path / "report.json").read_text())["inserted"] == 1


def test_bad_deck_is_reported_without_stopping_the_others(runner, monkeypatch):
    run, database, _ = runner
    broken = Mock(side_effect=ValueError("Incomplete"))
    with monkeypatch.context() as patcher:
        patcher.setattr("dc_importer.scraper.parse_deck", broken)
        result = run(*EVENT)
    assert result["status"] == "error"
    assert result["errors"][0] == {"event_id": 94041, "deck_id": 914043, "error": "Incomplete"}
    assert result["deck_attempts"] == 4 and len(result["errors"]) == 4
    assert not database.decks
    fixed = run(*EVENT)  # No backoff: the next run simply tries again.
    assert fixed["status"] == "success" and fixed["inserted"] == 4


def test_deck_rejected_by_the_database_does_not_block_its_batch(runner):
    run, database, _ = runner
    database.reject = {914044}
    result = run(*EVENT)
    assert result["status"] == "error" and result["inserted"] == 3
    assert result["errors"] == [{"deck_id": 914044, "error": "Bad list"}]
    assert set(database.decks) == {914043, 914045, 914046}


def test_names_scryfall_cannot_find_keep_their_decks(runner):
    run, database, _ = runner
    FakeHTTP.not_on_scryfall = {"Island"}
    result = run(*EVENT)
    assert result["status"] == "success" and result["inserted"] == 4
    assert result["cards_not_found"] == ["Island"]
    assert database.rpc("missing_cards", {}) == ["Island"]  # Still listed for a later sync.


def test_sync_cards_stores_front_and_back_names():
    database = FakeDatabase()
    database.decks = {
        1: {
            "main_commander": "Emeritus of Woe",
            "secondary_commander": None,
            "companion": None,
            "cards": [{"name": "Fire", "qty": 1}, {"name": "Demonic Tutor", "qty": 1}],
        }
    }
    http = Mock()
    http.collection.return_value = {
        "data": [
            {"name": "Demonic Tutor", "scryfall_uri": "https://scryfall.com/card/2x2/1/dt?x=1"},
            {
                "name": "Emeritus of Woe // Demonic Tutor",
                "card_faces": [{"name": "Emeritus of Woe"}, {"name": "Demonic Tutor"}],
            },
            {"name": "Fire // Ice", "card_faces": [{"name": "Fire"}, {"name": "Ice"}]},
        ]
    }
    result = sync_cards(http, database)
    assert http.collection.call_args.args[0] == ["Demonic Tutor", "Emeritus of Woe", "Fire"]
    assert result == {
        "cards_missing": 3,
        "cards_added": 3,
        "cards_fuzzy": [],
        "cards_not_found": [],
    }
    stored = {card["name"]: card for card in database.cards}
    assert stored["Demonic Tutor"] == {
        "name": "Demonic Tutor",
        "back_name": None,
        "scryfall_url": "https://scryfall.com/card/2x2/1/dt",
    }
    assert stored["Emeritus of Woe"]["back_name"] == "Demonic Tutor"
    assert stored["Fire"]["back_name"] == "Ice"
    assert sync_cards(http, database)["cards_missing"] == 0
    assert http.collection.call_count == 1


def test_sync_cards_never_stores_a_card_under_a_name_no_deck_used():
    database = FakeDatabase()
    database.decks = {
        1: {
            "main_commander": "Demonic Tutor",
            "secondary_commander": None,
            "companion": None,
            "cards": [],
        }
    }
    http = Mock()
    # If Scryfall answered "Demonic Tutor" with the two-face card, nothing is stored for it,
    # neither from the exact lookup nor from the fuzzy retry.
    http.collection.return_value = {"data": [{"name": "Emeritus of Woe // Demonic Tutor"}]}
    http.named.return_value = {"name": "Emeritus of Woe // Demonic Tutor"}
    result = sync_cards(http, database)
    assert result["cards_added"] == 0 and result["cards_not_found"] == ["Demonic Tutor"]
    assert database.cards == []


def deck_using(*names):
    return {
        1: {
            "main_commander": names[0],
            "secondary_commander": None,
            "companion": None,
            "cards": [{"name": name, "qty": 1} for name in names[1:]],
        }
    }


def test_fuzzy_retry_stores_a_respelled_name_under_the_decks_spelling():
    database = FakeDatabase()
    database.decks = deck_using("With Great Power...", "Lightning Blot", "Unknown Card")
    http = Mock()
    http.collection.return_value = {"data": [{"name": "With Great Power . . ."}]}
    fuzzy = {
        "With Great Power...": {
            "name": "With Great Power . . .",
            "scryfall_uri": "https://scryfall.com/card/spm/1/with-great-power?utm_source=api",
        },
        "Lightning Blot": {"name": "Lightning Bolt"},  # A typo is a different spelling of letters.
        "Unknown Card": None,
    }
    http.named.side_effect = fuzzy.get
    result = sync_cards(http, database)
    assert database.cards == [
        {
            "name": "With Great Power...",
            "back_name": None,
            "scryfall_url": "https://scryfall.com/card/spm/1/with-great-power",
        }
    ]
    assert result["cards_fuzzy"] == [
        {"name": "With Great Power...", "scryfall_name": "With Great Power . . ."}
    ]
    assert result["cards_not_found"] == ["Lightning Blot", "Unknown Card"]
    assert database.rpc("missing_cards", {}) == ["Lightning Blot", "Unknown Card"]


def listing(events, next_url=None, archive_url=None):
    rows = "".join(
        f'<tr class="hover_tr"><td><a href="event?e={identity}&f=EDH">Event</a></td>'
        f"<td>{when}</td></tr>"
        for identity, when in events
    )
    links = "".join(
        f'<a href="{url}">{label}</a>'
        for url, label in [(next_url, "Next"), (archive_url, "All Commander decks")]
        if url
    )
    return (
        "<title>Duel Commander events and metagame</title>"
        f'<table class="Stable">{rows}</table>{links}'
    )


def ids(events):
    return [event["source_event_id"] for event in events]


def test_discovery_stops_at_window_start_and_reports_truncation():
    page2 = ARCHIVE + "&cp=2"
    pages = {
        INDEX: listing([(4, "17/11/26"), (3, "16/11/26")], archive_url=ARCHIVE),
        ARCHIVE: listing([(4, "17/11/26"), (3, "16/11/26")], next_url=page2),
        page2: listing([(2, "10/11/26"), (1, "31/10/26")], next_url=ARCHIVE + "&cp=3"),
    }
    http = Mock()
    http.page.side_effect = lambda url: Page(pages[url], url)
    window = (date(2026, 11, 1), date(2026, 12, 1))
    capped = {"listing_pages": 0}
    assert ids(discover(http, *window, 2, True, capped)) == [3, 4]
    assert capped["discovery_truncated"]
    complete = {"listing_pages": 0}
    assert ids(discover(http, *window, 10, True, complete)) == [2, 3, 4]  # Oldest first.
    assert not complete["discovery_truncated"] and complete["listing_pages"] == 3


def test_calendar_month_includes_october_boundaries_only():
    http = Mock()
    http.page.return_value = Page(
        listing([(4, "01/11/26"), (3, "31/10/26"), (2, "01/10/26"), (1, "30/09/26")]), INDEX
    )
    result = {"listing_pages": 0}
    assert ids(discover(http, date(2026, 10, 1), date(2026, 11, 1), 10, False, result)) == [2, 3]


def test_discovery_skips_newer_month_and_continues_into_requested_month():
    page2, page3 = ARCHIVE + "&cp=2", ARCHIVE + "&cp=3"
    pages = {
        INDEX: listing([(5, "17/11/26"), (4, "01/11/26")], archive_url=ARCHIVE),
        ARCHIVE: listing([(5, "17/11/26"), (4, "01/11/26")], next_url=page2),
        page2: listing([(3, "31/10/26"), (2, "01/10/26")], next_url=page3),
        page3: listing([(1, "30/09/26")]),
    }
    http = Mock()
    http.page.side_effect = lambda url: Page(pages[url], url)
    result = {"listing_pages": 0}
    found = discover(http, date(2026, 10, 1), date(2026, 11, 1), 10, True, result)
    assert result["listing_pages"] == 4
    assert not result["discovery_truncated"]
    assert ids(found) == [2, 3]


@pytest.mark.parametrize("until", [date(2025, 2, 1), date(2026, 1, 1)])
def test_2025_discovery_uses_year_archive_and_never_walks_2026_pages(until):
    year_url = INDEX + "&meta=901"
    page2 = year_url + "&cp=2"
    pages = {
        INDEX: listing([(10, "22/11/26")], next_url=INDEX + "&cp=2", archive_url=ARCHIVE)
        + f'<a href="{year_url}">All 2025 Decks</a>',
        year_url: listing([(9, "31/12/25"), (8, "01/02/25")], next_url=page2),
        page2: listing([(3, "31/01/25"), (2, "01/01/25")]),
    }
    http = Mock()
    http.page.side_effect = lambda url: Page(pages[url], url)
    report = {"listing_pages": 0}
    found = discover(http, date(2025, 1, 1), until, 10, True, report)
    assert ids(found) == ([2, 3] if until.year == 2025 else [2, 3, 8, 9])
    assert [call.args[0] for call in http.page.call_args_list] == [INDEX, year_url, page2]
    assert report["listing_year"] == 2025 and report["listing_pages"] == 3
    assert not report["discovery_truncated"]


def test_year_archive_page_limit_does_not_claim_complete_discovery():
    year_url = INDEX + "&meta=901"
    pages = {
        INDEX: listing([(10, "22/11/26")]) + f'<a href="{year_url}">All 2025 Decks</a>',
        year_url: listing([(9, "31/12/25")], next_url=year_url + "&cp=2"),
    }
    http = Mock()
    http.page.side_effect = lambda url: Page(pages[url], url)
    report = {"listing_pages": 0}
    found = discover(http, date(2025, 1, 1), date(2025, 2, 1), 2, True, report)
    assert not found and report["discovery_truncated"]


def test_multiple_year_window_keeps_the_all_years_archive():
    year_url = INDEX + "&meta=901"
    pages = {
        INDEX: listing([(10, "22/11/26")], archive_url=ARCHIVE)
        + f'<a href="{year_url}">All 2025 Decks</a>',
        ARCHIVE: listing([(3, "01/01/26"), (2, "31/12/25"), (1, "30/11/25")]),
    }
    http = Mock()
    http.page.side_effect = lambda url: Page(pages[url], url)
    report = {"listing_pages": 0}
    found = discover(http, date(2025, 12, 1), date(2026, 2, 1), 10, True, report)
    assert ids(found) == [2, 3] and report["listing_year"] is None
    assert [call.args[0] for call in http.page.call_args_list] == [INDEX, ARCHIVE]


def test_runtime_failure_report_is_not_a_success(runner, monkeypatch):
    run, _, tmp_path = runner
    monkeypatch.setattr(
        "dc_importer.scraper.parse_event", Mock(side_effect=RuntimeError("Unexpected"))
    )
    with pytest.raises(RuntimeError):
        run(*EVENT)
    report = json.loads((tmp_path / "report.json").read_text())
    assert report["status"] == "error"
    assert report["stop_reason"] == "Unexpected RuntimeError"


def test_complete_month_import_reports_coverage_and_timing(runner, monkeypatch):
    run, database, _ = runner
    listing_html = listing(
        [(94041, "31/10/26"), (94042, "01/11/26"), (94043, "30/09/26")], archive_url=ARCHIVE
    )
    monkeypatch.setattr("dc_importer.scraper.PoliteHTTP", source(listing_html, {94041: "31/10/26"}))
    result = run("--since", "2026-10-01", "--until", "2026-11-01")
    assert result["status"] == "success" and result["coverage_complete"]
    assert result["inserted"] == 4 and result["events_found"] == 1
    assert result["events_checked"] == 1 and result["decks_found"] == 4
    assert result["resume_since"] is None
    assert result["window_before"] == "2026-11-01"
    assert result["elapsed_seconds"] >= 0 and result["decks_per_minute"] > 0
    assert all(d["event_date"] == "2026-10-31" for d in database.decks.values())


def test_invalid_date_window_does_not_open_a_client(runner):
    run, database, _ = runner
    with pytest.raises(ValueError, match="end date"):
        run("--since", "2026-10-01", "--until", "2026-10-01")
    assert not database.calls


def test_saved_inventory_imports_decks_without_any_listing_requests(runner, monkeypatch):
    _, database, tmp_path = runner
    # Any listing request would fail parsing this deliberately invalid listing fixture.
    monkeypatch.setattr(
        "dc_importer.scraper.PoliteHTTP", source("no listing needed", {94041: "31/01/25"})
    )
    args = parser().parse_args(
        [
            "scrape",
            "--since",
            "2025-01-01",
            "--until",
            "2025-02-01",
            "--report",
            str(tmp_path / "saved.json"),
        ]
    )
    result = scrape(
        args,
        discovered_events=[
            {"source_event_id": 94041, "event_date": "2025-01-31", "title": "January event"}
        ],
    )
    assert result["coverage_complete"] and result["inserted"] == 4
    assert result["discovery_source"] == "saved_inventory" and result["listing_pages"] == 0
    assert all(row["event_date"] == "2025-01-31" for row in database.decks.values())


@pytest.mark.parametrize("when", ["2024-12-31", "2025-02-01", "2026-01-01"])
def test_inventory_outside_month_is_rejected_before_database_calls(runner, when):
    _, database, tmp_path = runner
    args = parser().parse_args(
        [
            "scrape",
            "--since",
            "2025-01-01",
            "--until",
            "2025-02-01",
            "--report",
            str(tmp_path / "outside.json"),
        ]
    )
    with pytest.raises(ValueError, match="outside"):
        scrape(
            args,
            discovered_events=[
                {"source_event_id": 94041, "event_date": when, "title": "Outside January"}
            ],
        )
    assert not database.calls and not args.report.exists()


def test_source_event_date_is_rechecked_even_when_inventory_date_is_valid(runner):
    _, database, tmp_path = runner
    args = parser().parse_args(
        [
            "scrape",
            "--since",
            "2025-01-01",
            "--until",
            "2025-02-01",
            "--report",
            str(tmp_path / "changed.json"),
        ]
    )
    result = scrape(
        args,
        discovered_events=[
            {"source_event_id": 94041, "event_date": "2025-01-31", "title": "January event"}
        ],
    )
    # The source fixture actually says November 2026; the saved January date cannot bypass it.
    assert result["status"] == "error" and not result["coverage_complete"]
    assert not database.decks
