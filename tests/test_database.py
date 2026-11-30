import json
from copy import deepcopy

import psycopg
import pytest
from conftest import FIXTURES

from dc_importer.client import rpc
from dc_importer.db import migrate
from dc_importer.repository import upsert_decks

pytestmark = pytest.mark.integration
# Only this test's rows, so it also works against a database that already holds real data.
ME = "source_deck_id = 1001"
MINE = "source_deck_id between 1001 and 1006"
MY_CARDS = "name like 'Test %' or name = 'Not A Card'"


def actions(db, rows):
    return [result["action"] for result in upsert_decks(db, rows)]


def variant(deck, **changes):
    row = deepcopy(deck)
    row.update(changes)
    return row


def test_decks_and_cards_contract(database, deck):
    db = database
    assert migrate(db) == ["202611200001_simple_decks_and_cards.sql"]
    assert db.execute(
        "select tablename from pg_tables where schemaname='public' order by tablename"
    ).fetchall() == [("bans",), ("cards",), ("decks",)]

    cards = json.loads((FIXTURES / "cards.json").read_text(encoding="utf-8"))
    assert rpc(db, "upsert_cards", {"p_cards": cards})["inserted"] == len(cards)
    assert rpc(db, "upsert_cards", {"p_cards": cards})["unchanged"] == len(cards)
    moved = variant(cards[0], scryfall_url="https://scryfall.com/card/new/1/test-commander-a")
    assert rpc(db, "upsert_cards", {"p_cards": [moved]})["updated"] == 1
    assert "Test Island" not in rpc(db, "missing_cards", {})

    # Insert, then the database decides unchanged vs updated.
    assert actions(db, [deck]) == ["inserted"]
    saved = db.execute(f"select id,last_updated from public.decks where {ME}").fetchone()
    reordered = variant(deck, cards=list(reversed(deck["cards"])))
    split = deepcopy(deck)
    split["cards"][0]["qty"] -= 1
    split["cards"].append({"name": "Test Island", "qty": 1})
    assert actions(db, [reordered, split]) == ["unchanged", "unchanged"]
    assert db.execute(f"select id,last_updated from public.decks where {ME}").fetchone() == saved
    changed = variant(deck, pilot="Someone Else")
    assert actions(db, [changed]) == ["updated"]
    row = db.execute(f"select id,last_updated,pilot from public.decks where {ME}").fetchone()
    assert row[0] == saved[0] and row[1] > saved[1] and row[2] == "Someone Else"

    # One call per batch: good decks are saved, bad ones are reported individually.
    league = variant(deck, source_deck_id=1002, platform="mtgo", event_kind="league", placement="5")
    partner = variant(
        deck,
        source_deck_id=1003,
        secondary_commander="Test Commander B",
        companion="Test Companion",
    )
    partner["cards"] = [{"name": "Test Island", "qty": 97}, {"name": "Test Counterspell", "qty": 1}]
    short = variant(deck, source_deck_id=1004)
    short["cards"] = [{"name": "Test Island", "qty": 97}, {"name": "Test Counterspell", "qty": 1}]
    unknown = variant(deck, source_deck_id=1005)
    unknown["cards"] = [{"name": "Test Island", "qty": 98}, {"name": "Not A Card", "qty": 1}]
    doubled = variant(deck, source_deck_id=1006)
    doubled["cards"] = [{"name": "Test Island", "qty": 98}, {"name": "Test Commander A", "qty": 1}]
    results = upsert_decks(db, [league, partner, short, unknown, doubled])
    assert [r["action"] for r in results] == ["inserted", "inserted", "error", "inserted", "error"]
    assert "got 99" in results[2]["error"]
    assert "commander" in results[4]["error"]
    # Decks are saved before their cards; missing_cards lists what still needs storing.
    assert "Not A Card" in rpc(db, "missing_cards", {})
    assert rpc(db, "upsert_cards", {"p_cards": [{"name": "Not A Card"}]})["inserted"] == 1
    assert "Not A Card" not in rpc(db, "missing_cards", {})
    placement = db.execute("select placement from public.decks where source_deck_id=1002")
    assert placement.fetchone() == ("1",)  # MTGO league lists are always first.
    assert db.execute(
        "select secondary_commander,companion from public.decks where source_deck_id=1003"
    ).fetchone() == ("Test Commander B", "Test Companion")
    assert db.execute(f"select count(*) from public.decks where {MINE}").fetchone()[0] == 4

    for role in ("anon", "authenticated"):
        db.execute(f"set role {role}")
        for statement in (
            "select * from public.decks",
            "select * from public.cards",
            "select * from public.bans",
            "select public.bans_on('2025-01-01')",
            "select public.missing_cards()",
            "select public.upsert_decks('[]')",
        ):
            # A savepoint keeps the expected failure from aborting an outer transaction.
            with pytest.raises(psycopg.Error), db.transaction():
                db.execute(statement)
        db.execute("reset role")
    db.execute("set role service_role")
    assert actions(db, [changed]) == ["unchanged"]
    db.execute("reset role")
    migrate(db)  # Re-running the migration keeps every row.
    assert db.execute(f"select count(*) from public.decks where {MINE}").fetchone()[0] == 4
    assert db.execute(f"select count(*) from public.cards where {MY_CARDS}").fetchone()[0] == (
        len(cards) + 1
    )


def test_ban_periods(database):
    db = database
    banned = {
        "card_name": "Test Banned",
        "ban_type": "banned",
        "banned_on": "2024-01-01",
        "unbanned_on": None,
        "source_url": "https://duelcommander.org/a",
        "unban_source_url": None,
        "notes": "banned before 2024",
    }
    commander = variant(banned, ban_type="banned_as_commander", banned_on="2025-02-01", notes=None)
    assert rpc(db, "upsert_bans", {"p_bans": [banned, commander]})["inserted"] == 2
    assert rpc(db, "upsert_bans", {"p_bans": [banned]})["unchanged"] == 1
    unbanned = variant(
        banned, unbanned_on="2025-02-01", unban_source_url="https://duelcommander.org/b"
    )
    assert rpc(db, "upsert_bans", {"p_bans": [unbanned]})["updated"] == 1

    overlap = variant(banned, banned_on="2024-06-01")
    restricted = variant(banned, ban_type="restricted", banned_on="2026-01-01")
    backwards = variant(banned, banned_on="2026-01-01", unbanned_on="2025-01-01")
    results = rpc(db, "upsert_bans", {"p_bans": [overlap, restricted, backwards]})["bans"]
    assert [r["action"] for r in results] == ["error", "error", "error"]
    assert "Overlaps" in results[0]["error"]

    def on(day):
        rows = rpc(db, "bans_on", {"p_date": day})
        return [r["ban_type"] for r in rows if r["card_name"] == "Test Banned"]

    assert on("2023-12-31") == []
    assert on("2024-01-01") == ["banned"]
    assert on("2025-01-31") == ["banned"]
    assert on("2025-02-01") == ["banned_as_commander"]  # The unban day is no longer banned.
    assert "Test Banned" in rpc(db, "missing_cards", {})  # Banned cards get a cards row too.
