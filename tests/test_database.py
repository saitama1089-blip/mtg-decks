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
    assert migrate(db) == [
        "202611200001_simple_decks_and_cards.sql",
        "202612010001_commander_staples.sql",
        "202612010002_commander_sets.sql",
    ]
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


STAPLES_COMMANDER = "Tést Staples, the Fírst"


def staples_deck(deck, deck_id, day, cards, secondary=None, commander=STAPLES_COMMANDER):
    main = [{"name": name, "qty": 1} for name in cards]
    # Basic lands fill the rest; they are never counted as staples.
    main.append({"name": "Island", "qty": (98 if secondary else 99) - len(cards)})
    return variant(
        deck,
        source_deck_id=deck_id,
        main_commander=commander,
        secondary_commander=secondary,
        companion=None,
        event_date=day,
        source_url=f"https://mtgtop8.com/event?e=9002&d={deck_id}&f=EDH",
        cards=main,
    )


def staples(db, commanders, share=0.8, since=None, until=None):
    return db.execute(
        "select public.commander_staples(%s::text[], %s::numeric, %s::date, %s::date)",
        [commanders, share, since, until],
    ).fetchone()[0]


def search(db, query, limit=20):
    return db.execute("select public.search_commanders(%s, %s)", [query, limit]).fetchone()[0]


def uses_index(db, where, index):
    db.execute("set enable_seqscan = off")
    try:
        plan = db.execute(f"explain select 1 from public.decks d where {where}").fetchall()
    finally:
        db.execute("reset enable_seqscan")
    return any(index in row[0] for row in plan)


def test_commander_staples_and_search(database, deck):
    db = database
    always, four, three = "Staple Always", "Staple Four", "Staple Three"
    rows = [
        staples_deck(deck, 2001, "2026-01-10", [always, four, three]),
        staples_deck(deck, 2002, "2026-02-10", [always, four, three]),
        staples_deck(deck, 2003, "2026-03-10", [always, four, three]),
        staples_deck(deck, 2004, "2026-04-10", [always, four]),
        staples_deck(deck, 2005, "2026-05-10", [always]),
        staples_deck(deck, 2006, "2026-06-10", [always, "Pair Only"], secondary="Partner Twó"),
    ]
    # The importer saves as service_role, which evaluates the new index expressions.
    db.execute("set role service_role")
    assert actions(db, rows) == ["inserted"] * 6

    assert db.execute("select public.name_key('Ratonhnhaké:ton')").fetchone()[0] == (
        "ratonhnhaketon"
    )
    pair_key = "partnertwo|teststaplesthefirst"
    assert db.execute(
        "select public.commander_group_key('Tést Staples, the Fírst', 'Partner Twó'),"
        " public.commander_group_key('Partner Twó', 'Tést Staples, the Fírst')"
    ).fetchone() == (pair_key, pair_key)

    # Solo decks only; spelling, case and accents are ignored. 80% is inclusive.
    solo = staples(db, ["test staples THE first"])
    assert solo["key"] == "teststaplesthefirst"
    assert solo["commanders"] == [STAPLES_COMMANDER]
    assert (solo["decks"], solo["first_date"], solo["last_date"]) == (
        5,
        "2026-01-10",
        "2026-05-10",
    )
    assert solo["cards"] == [
        {"name": always, "decks": 5, "share": 1.0},
        {"name": four, "decks": 4, "share": 0.8},
    ]
    assert [c["name"] for c in staples(db, [STAPLES_COMMANDER], share=0.6)["cards"]] == [
        always,
        four,
        three,
    ]

    # The pair matches in either order and never mixes with solo decks.
    pair = staples(db, ["PARTNER TWO", STAPLES_COMMANDER])
    assert (pair["key"], pair["decks"]) == (pair_key, 1)
    assert pair["commanders"] == ["Partner Twó", STAPLES_COMMANDER]
    # Equal deck counts are ordered by name.
    assert [c["name"] for c in pair["cards"]] == ["Pair Only", always]

    # [p_since, p_until)
    assert [c["name"] for c in staples(db, [STAPLES_COMMANDER], since="2026-03-01")["cards"]] == [
        always
    ]
    early = staples(db, [STAPLES_COMMANDER], until="2026-03-01")
    assert early["decks"] == 2 and len(early["cards"]) == 3

    nobody = staples(db, ["Nobody At All"])
    assert (nobody["decks"], nobody["cards"], nobody["commanders"]) == (0, [], None)

    found = search(db, "staples")
    assert [(g["key"], g["decks"]) for g in found] == [
        ("teststaplesthefirst", 5),
        (pair_key, 1),
    ]
    assert found[0]["commanders"] == [STAPLES_COMMANDER]
    assert found[0]["last_date"] == "2026-05-10"
    assert [g["key"] for g in search(db, "Twó")] == [pair_key]  # Partner names match too.
    assert len(search(db, "staples", limit=1)) == 1
    assert search(db, "zzz-no-such") == []

    for statement, params in (
        ("select public.search_commanders('ab')", None),
        ("select public.search_commanders('staples', 0)", None),
        ("select public.commander_staples(array['a','b','c'])", None),
        (
            "select public.commander_staples(array[%s, 'test staples the first'])",
            [STAPLES_COMMANDER],
        ),
        ("select public.commander_staples(array['a'], 0)", None),
        ("select public.commander_staples(array['a'], 0.8, '2026-02-01', '2026-01-01')", None),
    ):
        with pytest.raises(psycopg.Error), db.transaction():
            db.execute(statement, params)
    db.execute("reset role")

    # The functions' lookups use the new indexes.
    group = "public.commander_group_key(d.main_commander, d.secondary_commander) = 'x'"
    assert uses_index(db, group, "decks_commander_group_date")
    name = "public.name_key(d.main_commander) like '%abc%'"
    assert uses_index(db, name, "decks_main_commander_trgm")
    partner_name = "public.name_key(d.secondary_commander) like '%abc%'"
    assert uses_index(db, partner_name, "decks_secondary_commander_trgm")

    for role in ("anon", "authenticated"):
        db.execute(f"set role {role}")
        for statement in (
            "select public.search_commanders('staples')",
            "select public.commander_staples(array['Kefka, Court Mage'])",
            "select public.name_key('x')",
            "select public.commander_group_key('x', null)",
        ):
            with pytest.raises(psycopg.Error), db.transaction():
                db.execute(statement)
        db.execute("reset role")


def set_staples(db, keys, share=0.8, since=None, until=None):
    return db.execute(
        "select public.staples_for_sets(%s::text[], %s::numeric, %s::date, %s::date)",
        [keys, share, since, until],
    ).fetchone()[0]


def test_staples_for_commander_sets(database, deck):
    db = database
    shared, alpha, beta = "Set Card Shared", "Set Card Alpha", "Set Card Beta"
    rows = [
        staples_deck(deck, 3001, "2026-01-05", [shared, alpha], commander="Set Alpha"),
        staples_deck(deck, 3002, "2026-02-05", [shared, alpha], commander="Set Alpha"),
        staples_deck(deck, 3003, "2026-03-05", [shared, alpha], commander="Set Alpha"),
        staples_deck(deck, 3004, "2026-04-05", [shared], commander="Set Alpha"),
        staples_deck(
            deck, 3005, "2026-05-05", [shared, beta], secondary="Set Gamma", commander="Set Beta"
        ),
        staples_deck(
            deck, 3006, "2026-06-05", [shared, beta], secondary="Set Beta", commander="Set Gamma"
        ),
    ]
    db.execute("set role service_role")
    assert actions(db, rows) == ["inserted"] * 6

    # Every commander set appears once, pair order ignored, most decks first.
    listed = db.execute("select public.list_commander_sets()").fetchone()[0]
    mine = {s["key"]: s for s in listed if s["key"] in ("setalpha", "setbeta|setgamma")}
    assert mine["setalpha"]["decks"] == 4
    assert mine["setalpha"]["commanders"] == ["Set Alpha"]
    assert mine["setbeta|setgamma"]["decks"] == 2
    assert mine["setbeta|setgamma"]["commanders"] == ["Set Beta", "Set Gamma"]
    assert (mine["setalpha"]["first_date"], mine["setalpha"]["last_date"]) == (
        "2026-01-05",
        "2026-04-05",
    )
    counts = [s["decks"] for s in listed]
    assert counts == sorted(counts, reverse=True)

    # Pooled by deck across both sets: 6 decks.
    pooled = set_staples(db, ["setalpha", "setbeta|setgamma"])
    assert (pooled["decks"], pooled["first_date"], pooled["last_date"]) == (
        6,
        "2026-01-05",
        "2026-06-05",
    )
    assert pooled["sets"] == [
        {"key": "setalpha", "commanders": ["Set Alpha"], "decks": 4},
        {"key": "setbeta|setgamma", "commanders": ["Set Beta", "Set Gamma"], "decks": 2},
    ]
    assert pooled["cards"] == [{"name": shared, "decks": 6, "share": 1.0}]
    # Alpha is in 3 of 6 decks: 50% is inclusive; beta (2 of 6) stays out.
    assert [c["name"] for c in set_staples(db, ["setalpha", "setbeta|setgamma"], 0.5)["cards"]] == [
        shared,
        alpha,
    ]
    assert set_staples(db, ["setalpha", "setbeta|setgamma"], since="2026-04-01")["decks"] == 3
    assert set_staples(db, ["setalpha"], until="2026-02-01")["decks"] == 1

    nothing = set_staples(db, ["no-such-set"])
    assert (nothing["decks"], nothing["sets"], nothing["cards"]) == (0, [], [])

    for statement, params in (
        ("select public.staples_for_sets(array[]::text[])", None),
        ("select public.staples_for_sets(%s::text[])", [[f"k{i}" for i in range(201)]]),
        ("select public.staples_for_sets(array['setalpha'], 0)", None),
        (
            "select public.staples_for_sets(array['setalpha'], 0.8, '2026-02-01', '2026-01-01')",
            None,
        ),
    ):
        with pytest.raises(psycopg.Error), db.transaction():
            db.execute(statement, params)
    db.execute("reset role")

    many = (
        "public.commander_group_key(d.main_commander, d.secondary_commander) = any(array['a','b'])"
    )
    assert uses_index(db, many, "decks_commander_group_date")

    for role in ("anon", "authenticated"):
        db.execute(f"set role {role}")
        for statement in (
            "select public.list_commander_sets()",
            "select public.staples_for_sets(array['setalpha'])",
        ):
            with pytest.raises(psycopg.Error), db.transaction():
                db.execute(statement)
        db.execute("reset role")
