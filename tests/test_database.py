import json
from copy import deepcopy
from datetime import timedelta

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
        "202612120001_card_eras.sql",
        "202612150001_decks_with_banned_cards.sql",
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
    # With p_updated_since (an ISO string, as the importer sends it), only decks saved or changed
    # since then: the deck saved at that moment counts, a later moment leaves it out.
    saved_at = db.execute("select last_updated from public.decks where source_deck_id=1005")
    saved_at = saved_at.fetchone()[0]
    since = {"p_updated_since": saved_at.isoformat()}
    assert "Not A Card" in rpc(db, "missing_cards", since)
    later = {"p_updated_since": (saved_at + timedelta(microseconds=1)).isoformat()}
    assert "Not A Card" not in rpc(db, "missing_cards", later)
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
    # Bans are always read, however recent the decks asked about.
    future = {"p_updated_since": "2999-01-01T00:00:00+00:00"}
    assert "Test Banned" in rpc(db, "missing_cards", future)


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
    assert uses_index(db, group, "decks_commander_group_covering")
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

    # A date window [since, until) counts only its decks; sets with none are left out.
    def windowed(since=None, until=None):
        found = db.execute(
            "select public.list_commander_sets(%s::date, %s::date)", [since, until]
        ).fetchone()[0]
        return {s["key"]: s for s in found if s["key"] in ("setalpha", "setbeta|setgamma")}

    assert windowed() == mine
    since_march = windowed("2026-03-05")
    assert (since_march["setalpha"]["decks"], since_march["setbeta|setgamma"]["decks"]) == (2, 2)
    assert (since_march["setalpha"]["first_date"], since_march["setalpha"]["last_date"]) == (
        "2026-03-05",
        "2026-04-05",
    )
    # The end is exclusive: the 2026-05-05 deck is out, so only Set Alpha is left.
    spring = windowed("2026-02-01", "2026-05-05")
    assert list(spring) == ["setalpha"]
    assert spring["setalpha"]["decks"] == 3
    assert windowed(until="2026-01-05") == {}
    assert windowed("2026-06-06") == {}
    # Most decks first holds inside a window too: the pair (2) now passes Set Alpha (1).
    late = db.execute("select public.list_commander_sets('2026-04-01')").fetchone()[0]
    late = [s["key"] for s in late if s["key"] in ("setalpha", "setbeta|setgamma")]
    assert late == ["setbeta|setgamma", "setalpha"]
    # Called by name, as PostgREST does.
    named = db.execute(
        "select public.list_commander_sets(p_until => '2026-03-01'::date)"
    ).fetchone()[0]
    assert {s["key"]: s["decks"] for s in named if s["key"] == "setalpha"} == {"setalpha": 2}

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
        ("select public.list_commander_sets('2026-02-01', '2026-02-01')", None),
    ):
        with pytest.raises(psycopg.Error), db.transaction():
            db.execute(statement, params)
    db.execute("reset role")

    many = (
        "public.commander_group_key(d.main_commander, d.secondary_commander) = any(array['a','b'])"
    )
    assert uses_index(db, many, "decks_commander_group_covering")
    # Without a window, list_commander_sets needs no deck row: everything it reads is in the
    # covering index. A narrow window may instead read decks_event_date's range. Its query is
    # the body's `return (...)`.
    body = db.execute(
        "select prosrc from pg_proc"
        " where oid = 'public.list_commander_sets(date, date)'::regprocedure"
    ).fetchone()[0]
    query = body[body.index("return (") + len("return (") : body.rindex(");")]

    def sets_plan(since, until):
        sql = query.replace("p_since", f"{since}::date").replace("p_until", f"{until}::date")
        return "\n".join(row[0] for row in db.execute(f"explain {sql}").fetchall())

    db.execute("set enable_seqscan = off")
    try:
        assert "Index Only Scan using decks_commander_group_covering" in sets_plan("null", "null")
        window = sets_plan("'2026-03-01'", "'2026-05-01'")
        assert "decks_commander_group_covering" in window or "decks_event_date" in window
    finally:
        db.execute("reset enable_seqscan")
    # The importer's missing_cards(p_updated_since) reads only the recent decks.
    assert uses_index(db, "d.last_updated >= now() - interval '7 days'", "decks_last_updated")

    for role in ("anon", "authenticated"):
        db.execute(f"set role {role}")
        for statement in (
            "select public.list_commander_sets()",
            "select public.staples_for_sets(array['setalpha'])",
        ):
            with pytest.raises(psycopg.Error), db.transaction():
                db.execute(statement)
        db.execute("reset role")


ERA_COMMANDER = "Era Commander"
# One deck on the 15th of every month of 2025, and the months each card is played in.
ERA_PLAYS = {
    "Era Plain": range(1, 13),
    "Era Banned": range(1, 9),  # Banned 2025-07-28; the August deck plays it anyway.
    "Era New": [4, 5, 7, 8, 9, 10, 11, 12],  # Released 2025-04-11.
    "Era Unbanned": [10, 11, 12],  # Banned before 2024, unbanned 2025-09-29.
    "Era Always Banned": [1],  # Banned for the whole data period.
    "Era Moved": [6, 7, 8, 9, 10, 11],  # Banned, then only as commander from 2025-05-26.
    "Era Between": [1, 2, 5, 6, 7, 8, 9],  # Banned March-April and again from October.
    "Era Comeback": range(8, 13),  # Banned April-July; unplayed before, in every deck since.
    "Era Late Unban": [1, 2],  # Banned from March; unbanned after the last deck.
}


def era_ban(card, banned_on, unbanned_on=None, ban_type="banned"):
    return {
        "card_name": card,
        "ban_type": ban_type,
        "banned_on": banned_on,
        "unbanned_on": unbanned_on,
        "source_url": "https://duelcommander.org/test",
        "unban_source_url": None,
        "notes": None,
    }


def eras(db, share=0.7, **pool):
    if "keys" not in pool:
        pool.setdefault("commanders", [ERA_COMMANDER])
    return db.execute(
        "select public.staples_with_eras(%s::text[], %s::text[], %s::numeric)",
        [pool.get("commanders"), pool.get("keys"), share],
    ).fetchone()[0]


def by_month(db, card, **pool):
    if "keys" not in pool:
        pool.setdefault("commanders", [ERA_COMMANDER])
    return db.execute(
        "select public.card_usage_by_month(%s, %s::text[], %s::text[])",
        [card, pool.get("commanders"), pool.get("keys")],
    ).fetchone()[0]


def test_card_eras(database, deck):
    db = database
    rows = [
        staples_deck(
            deck,
            4000 + month,
            f"2025-{month:02d}-15",
            [card for card, months in ERA_PLAYS.items() if month in months],
            commander=ERA_COMMANDER,
        )
        for month in range(1, 13)
    ]
    db.execute("set role service_role")
    assert actions(db, rows) == ["inserted"] * 12

    # Release dates: stored with a card, kept when a later row lacks one, filled in later.
    plain = {"name": "Era Plain", "back_name": None, "scryfall_url": None}
    new = {**plain, "name": "Era New", "first_released_on": "2025-04-11"}
    assert rpc(db, "upsert_cards", {"p_cards": [{**plain, "first_released_on": "2020-01-01"}]})
    assert rpc(db, "upsert_cards", {"p_cards": [{**new, "first_released_on": None}]})
    waiting = rpc(db, "cards_without_release_date", {})
    assert "Era New" in waiting and "Era Plain" not in waiting
    saved = rpc(
        db,
        "set_release_dates",
        {
            "p_dates": [
                {"name": "Era New", "first_released_on": "2025-04-11"},
                {"name": "Era Plain", "first_released_on": "2020-01-01"},
                {"name": "Not Stored", "first_released_on": "2020-01-01"},
            ]
        },
    )
    assert saved == {"updated": 1, "unchanged": 1, "missing": 1}
    assert rpc(db, "upsert_cards", {"p_cards": [plain]})["unchanged"] == 1
    assert db.execute(
        "select first_released_on::text from public.cards where name = 'Era Plain'"
    ).fetchone() == ("2020-01-01",)
    assert "Era New" not in rpc(db, "cards_without_release_date", {})

    bans = [
        era_ban("Era Banned", "2025-07-28"),
        era_ban("ERA ALWAYS BANNED", "2024-01-01"),  # Ban names match on name_key.
        era_ban("Era Unbanned", "2024-01-01", "2025-09-29"),
        era_ban("Era Moved", "2024-01-01", "2025-05-26"),
        era_ban("Era Moved", "2025-05-26", ban_type="banned_as_commander"),
        era_ban("Era Between", "2025-03-01", "2025-05-01"),
        era_ban("Era Between", "2025-10-01"),
        era_ban("Era Comeback", "2025-04-01", "2025-08-01"),
        era_ban("Era Late Unban", "2025-03-01", "2026-06-01"),
        era_ban("Era Plain", "2025-01-01", ban_type="banned_as_companion"),
        era_ban("Era Unplayed Banned", "2025-07-28"),  # No deck plays it, nor is it stored.
    ]
    assert rpc(db, "upsert_bans", {"p_bans": bans})["inserted"] == len(bans)
    # Stored, released during 2025, and played by no deck.
    unplayed = [
        {**plain, "name": "Era Unplayed New", "first_released_on": "2025-10-05"},
        {**plain, "name": "Era Respelled", "first_released_on": "2025-06-20"},
    ]
    assert rpc(db, "upsert_cards", {"p_cards": unplayed})["inserted"] == 2

    result = eras(db)
    assert (result["key"], result["commanders"], result["decks"]) == (
        "eracommander",
        [ERA_COMMANDER],
        12,
    )
    cards = {card["name"]: card for card in result["cards"]}
    # Fair share first, then decks, then name. Era Always Banned has no legal deck.
    assert list(cards) == [
        "Era Plain",
        "Era Banned",
        "Era Between",
        "Era Comeback",
        "Era Unbanned",
        "Era Late Unban",
        "Era New",
        "Era Moved",
    ]
    # A card legal for the whole span (released earlier; companion bans don't count) is plain.
    assert cards["Era Plain"] == {"name": "Era Plain", "decks": 12, "share": 1.0}
    assert cards["Era Banned"] == {
        "name": "Era Banned",
        "decks": 8,
        "share": 0.667,
        "window": {"decks": 7, "with_card": 7, "share": 1.0},
        "bans": [{"banned_on": "2025-07-28"}],
        "eras": [{"kind": "before_ban", "until": "2025-07-28", "decks": 7, "with_card": 7}],
    }
    assert cards["Era New"]["released_on"] == "2025-04-11"
    assert cards["Era New"]["window"] == {"decks": 9, "with_card": 8, "share": 0.889}
    assert cards["Era New"]["eras"] == [
        {"kind": "since_release", "since": "2025-04-11", "decks": 9, "with_card": 8}
    ]
    assert cards["Era Unbanned"]["eras"] == [
        {"kind": "before_ban", "until": "2024-01-01", "decks": 0, "with_card": 0},
        {"kind": "since_unban", "since": "2025-09-29", "decks": 3, "with_card": 3},
    ]
    assert cards["Era Moved"]["bans"] == [{"banned_on": "2024-01-01", "unbanned_on": "2025-05-26"}]
    assert cards["Era Moved"]["window"] == {"decks": 7, "with_card": 6, "share": 0.857}
    assert cards["Era Between"]["eras"] == [
        {"kind": "before_ban", "until": "2025-03-01", "decks": 2, "with_card": 2},
        {
            "kind": "between_bans",
            "since": "2025-05-01",
            "until": "2025-10-01",
            "decks": 5,
            "with_card": 5,
        },
    ]
    # Only the latest legal period with decks counts: Era Between since its unban, until it was
    # banned again; Era Comeback since its unban (unplayed before its ban, it would be in 5 of 8
    # decks over both periods, under the line); Era Late Unban before its ban, since no deck
    # dates after its unban.
    assert cards["Era Between"]["window"] == {"decks": 5, "with_card": 5, "share": 1.0}
    assert cards["Era Comeback"]["window"] == {"decks": 5, "with_card": 5, "share": 1.0}
    assert [(e["kind"], e["decks"], e["with_card"]) for e in cards["Era Comeback"]["eras"]] == [
        ("before_ban", 3, 0),
        ("since_unban", 5, 5),
    ]
    assert cards["Era Late Unban"]["window"] == {"decks": 2, "with_card": 2, "share": 1.0}
    assert cards["Era Late Unban"]["eras"][-1] == {
        "kind": "since_unban",
        "since": "2026-06-01",
        "decks": 0,
        "with_card": 0,
    }

    # Every played card (a share just above 0): the always-banned card still has no legal deck.
    everything = {card["name"] for card in eras(db, share=0.000001)["cards"]}
    assert everything == set(cards)
    # Above 0.9, only cards whose fair share clears it.
    assert [c["name"] for c in eras(db, share=0.95)["cards"]] == list(cards)[:6]

    # The same pool by set key; the date window narrows the pool and the eras with it.
    pooled = eras(db, keys=["eracommander"])
    assert pooled["sets"] == [{"key": "eracommander", "commanders": [ERA_COMMANDER], "decks": 12}]
    assert pooled["cards"] == result["cards"]
    late = db.execute(
        "select public.staples_with_eras(array[%s], null, 0.7, '2025-08-01')", [ERA_COMMANDER]
    ).fetchone()[0]
    assert late["decks"] == 5 and "Era Banned" not in {c["name"] for c in late["cards"]}

    nobody = eras(db, commanders=["Nobody At All"])
    assert (nobody["decks"], nobody["cards"], nobody["commanders"]) == (0, [], None)

    # Listed cards (p_cards) come back whatever their share. One no deck plays gets its window
    # with no decks: 0 of the 3 decks since its October release, not 0 of all 12.
    def listed(names, share=1.0, commander=ERA_COMMANDER):
        return db.execute(
            "select public.staples_with_eras(array[%s], null, %s::numeric, p_cards => %s::text[])",
            [commander, share, names],
        ).fetchone()[0]

    names = [
        "Era Unplayed New // Back Face",  # By front face.
        "era-respelled",  # Stored as "Era Respelled".
        "Era Unplayed Banned",
        "Era Never Stored",
        "Island",  # Basic lands are left out, as everywhere.
        "Era New",  # Played: 8 of the 9 decks since its release, under the 100% line.
    ]
    answer = listed(names)
    got = {card["name"]: card for card in answer["cards"]}
    assert got["Era Unplayed New"] == {
        "name": "Era Unplayed New",
        "decks": 0,
        "share": 0,
        "window": {"decks": 3, "with_card": 0, "share": 0},
        "eras": [{"kind": "since_release", "since": "2025-10-05", "decks": 3, "with_card": 0}],
        "released_on": "2025-10-05",
    }
    assert got["Era Respelled"]["window"] == {"decks": 6, "with_card": 0, "share": 0}
    assert got["Era Respelled"]["released_on"] == "2025-06-20"
    # Banned from July 28: only the 7 decks before its ban count.
    assert got["Era Unplayed Banned"]["window"] == {"decks": 7, "with_card": 0, "share": 0}
    assert got["Era Unplayed Banned"]["bans"] == [{"banned_on": "2025-07-28"}]
    # Unknown to `cards` and never banned: no window, so over all 12 decks.
    assert got["Era Never Stored"] == {"name": "Era Never Stored", "decks": 0, "share": 0}
    assert "Island" not in got
    assert got["Era New"]["window"] == {"decks": 9, "with_card": 8, "share": 0.889}
    # Unlisted cards still follow the line: Era Moved (6 of 7 since its unban) stays out.
    assert "Era Moved" not in got and "Era Moved" in cards
    returned = {"Era Unplayed New", "Era Respelled", "Era Unplayed Banned", "Era Never Stored"}
    assert [c["name"] for c in answer["cards"] if c["name"] not in returned | {"Era New"}] == [
        c["name"] for c in eras(db, share=1.0)["cards"]
    ]
    # A pool with no decks has nothing to compare the list with.
    empty = listed(["Era Unplayed New"], commander="Nobody At All")
    assert (empty["decks"], empty["cards"]) == (0, [])

    # Monthly usage: any spelling, by front face; every month the data covers.
    history = by_month(db, "ERA BANNED // Back Face")
    assert history["card"] == "Era Banned"
    assert history["bans"] == [{"banned_on": "2025-07-28", "unbanned_on": None}]
    assert history["released_on"] is None
    months = {m["month"]: m for m in history["months"]}
    assert months["2025-01-01"] == {
        "month": "2025-01-01",
        "imported_decks": 1,
        "decks": 1,
        "with_card": 1,
    }
    assert [months[f"2025-{m:02d}-01"]["with_card"] for m in range(1, 13)] == [1] * 8 + [0] * 4
    assert list(months) == sorted(months)
    # Months with decks of other commanders only, and months nothing was imported.
    assert any(m["imported_decks"] > 0 and m["decks"] == 0 for m in history["months"])
    assert any(m["imported_decks"] == 0 for m in history["months"])
    stored = by_month(db, "era new", keys=["eracommander"])
    assert (stored["card"], stored["released_on"]) == ("Era New", "2025-04-11")
    stored_months = {m["month"]: m["with_card"] for m in stored["months"]}
    assert [stored_months[f"2025-{m:02d}-01"] for m in range(1, 13)] == [
        1 if m in ERA_PLAYS["Era New"] else 0 for m in range(1, 13)
    ]
    # A card no deck has played still gets its months, all zero.
    unseen = by_month(db, "Never Played")
    assert unseen["card"] == "Never Played"
    assert sum(m["with_card"] for m in unseen["months"]) == 0

    for statement, params in (
        ("select public.staples_with_eras()", None),
        ("select public.staples_with_eras(array['a'], array['b'])", None),
        ("select public.staples_with_eras(array['a','b','c'])", None),
        ("select public.staples_with_eras(null, array[]::text[])", None),
        ("select public.staples_with_eras(array['a'], null, 0)", None),
        (
            "select public.staples_with_eras(array['a'], null, 0.7, '2026-02-01', '2026-01-01')",
            None,
        ),
        ("select public.staples_with_eras(array['a'], p_cards => array[''])", None),
        ("select public.staples_with_eras(array['a'], p_cards => array[null]::text[])", None),
        (
            "select public.staples_with_eras(array['a'], p_cards => %s::text[])",
            [[f"Card {i}" for i in range(501)]],
        ),
        ("select public.card_usage_by_month('', array['a'])", None),
        ("select public.card_usage_by_month('x')", None),
        ('select public.set_release_dates(\'[{"name": "Era New"}]\')', None),
    ):
        with pytest.raises(psycopg.Error), db.transaction():
            db.execute(statement, params)
    db.execute("reset role")

    for role in ("anon", "authenticated"):
        db.execute(f"set role {role}")
        for statement in (
            "select public.staples_with_eras(array['Era Commander'])",
            "select public.card_usage_by_month('x', array['Era Commander'])",
            "select public.cards_without_release_date()",
            "select public.set_release_dates('[]')",
        ):
            with pytest.raises(psycopg.Error), db.transaction():
                db.execute(statement)
        db.execute("reset role")


def banned_decks(db, since=None, until=None):
    return db.execute(
        "select public.decks_with_banned_cards(%s::date, %s::date)", [since, until]
    ).fetchone()[0]


def test_decks_with_banned_cards(database, deck):
    db = database
    boss = "Bancheck Boss"

    def built(deck_id, day, cards, **changes):
        row = staples_deck(deck, deck_id, day, cards, commander=boss)
        row.update(changes)
        if changes.get("secondary_commander"):
            row["cards"][-1]["qty"] -= 1  # The pair takes one more slot of the 100.
        return row

    rows = [
        built(6001, "2023-06-10", ["Bancheck Outright"]),
        built(6002, "2023-06-10", [], main_commander="Bancheck Commander"),
        built(6003, "2023-06-10", ["Bancheck Commander"]),  # Fine in the 99.
        built(6004, "2023-06-10", [], companion="Bancheck Companion"),
        built(6005, "2023-06-10", ["Bancheck Companion"]),  # Fine in the main deck.
        built(6006, "2023-06-10", ["Bancheck Unbanned"]),  # After its unban.
        # During that ban, and before the other one began.
        built(6007, "2023-01-15", ["Bancheck Unbanned", "Bancheck Outright"]),
        built(6008, "2023-06-10", ["Bancheck Spelled"]),
        built(6009, "2023-06-10", [], secondary_commander="Bancheck Commander"),
        built(6010, "2023-06-10", [], companion="Bancheck Outright"),
    ]
    db.execute("set role service_role")
    assert actions(db, rows) == ["inserted"] * len(rows)
    bans = [
        era_ban("Bancheck Outright", "2023-03-01"),
        era_ban("Bancheck Commander", "2023-03-01", ban_type="banned_as_commander"),
        era_ban("Bancheck Companion", "2023-03-01", ban_type="banned_as_companion"),
        era_ban("Bancheck Unbanned", "2023-01-01", "2023-02-01"),
        # Decks spell it without accents; `cards` holds that spelling.
        era_ban("Bänchéck Spelled", "2023-03-01"),
    ]
    assert rpc(db, "upsert_bans", {"p_bans": bans})["inserted"] == len(bans)
    spelled = {"name": "Bancheck Spelled", "back_name": None, "scryfall_url": None}
    assert rpc(db, "upsert_cards", {"p_cards": [spelled]})["inserted"] == 1

    def mine(result):
        return [
            (r["source_deck_id"], r["slot"], r["card_name"], r["ban_type"])
            for r in result
            if 6001 <= r["source_deck_id"] <= 6010
        ]

    found = rpc(db, "decks_with_banned_cards", {})
    assert mine(found) == [
        (6007, "main", "Bancheck Unbanned", "banned"),
        (6001, "main", "Bancheck Outright", "banned"),
        (6002, "commander", "Bancheck Commander", "banned_as_commander"),
        (6004, "companion", "Bancheck Companion", "banned_as_companion"),
        (6008, "main", "Bancheck Spelled", "banned"),
        (6009, "commander", "Bancheck Commander", "banned_as_commander"),
        (6010, "companion", "Bancheck Outright", "banned"),
    ]
    by_deck = {r["source_deck_id"]: r for r in found}
    assert by_deck[6008]["ban_card_name"] == "Bänchéck Spelled"
    assert "ban_card_name" not in by_deck[6001]
    assert by_deck[6007]["unbanned_on"] == "2023-02-01"
    assert "unbanned_on" not in by_deck[6001]
    assert by_deck[6001]["source_url"] == "https://mtgtop8.com/event?e=9002&d=6001&f=EDH"
    # [p_since, p_until): only the decks dated inside.
    assert [r[0] for r in mine(banned_decks(db, "2023-06-01", "2023-07-01"))] == [
        6001,
        6002,
        6004,
        6008,
        6009,
        6010,
    ]
    assert mine(banned_decks(db, None, "2023-06-10")) == [
        (6007, "main", "Bancheck Unbanned", "banned")
    ]
    with pytest.raises(psycopg.Error, match="p_until must be after p_since"), db.transaction():
        banned_decks(db, "2023-06-10", "2023-06-10")
    db.execute("reset role")

    for role in ("anon", "authenticated"):
        db.execute(f"set role {role}")
        with pytest.raises(psycopg.Error), db.transaction():
            banned_decks(db)
        db.execute("reset role")
