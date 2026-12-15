from copy import deepcopy

import pytest

from dc_importer.models import card_name, check_deck, deck_row, name_key, scryfall_card

URL = "https://mtgtop8.com/event?e=1&d=2&f=EDH"


@pytest.fixture
def parsed():
    return {
        "source_deck_id": 2,
        "player_name": "Test Player",
        "placement_text": "3-4",
        "event": {
            "source_event_id": 1,
            "title": "Weekly",
            "event_date": "2026-10-09",
            "player_count": 12,
            "platform": "paper",
            "event_kind": "tournament",
        },
        "cards": [
            {"zone": "commander", "quantity": 1, "name": "Bruse Tarl"},
            {"zone": "commander", "quantity": 1, "name": "Thrasios"},
            {"zone": "main", "quantity": 90, "name": "Island"},
            {"zone": "main", "quantity": 7, "name": "Fire / Ice"},
            {"zone": "main", "quantity": 1, "name": "Island"},
            {"zone": "companion", "quantity": 1, "name": "Jegantha"},
        ],
    }


def test_name_key_and_front_face_names():
    assert name_key("  Glarb’s   CARD ") == "glarb's card"
    assert card_name("Fire / Ice") == "Fire" and card_name("Fire // Ice") == "Fire"
    assert card_name("Demonic Tutor") == "Demonic Tutor"


def test_alchemy_names_count_as_the_original_card(parsed):
    assert card_name("A-Orcish Bowmasters") == "Orcish Bowmasters"
    assert card_name("A-Alrund, God of the Cosmos // Hakka, Whispering Raven") == (
        "Alrund, God of the Cosmos"
    )
    parsed["cards"][0]["name"] = "A-Lier, Disciple of the Drowned"
    parsed["cards"][3]["name"] = "A-Fire // Ice"
    row = deck_row(parsed, URL)
    assert row["main_commander"] == "Lier, Disciple of the Drowned"
    assert row["cards"] == [{"name": "Fire", "qty": 7}, {"name": "Island", "qty": 91}]
    # The original card and its Alchemy name are the same card for the deck rules.
    parsed["cards"][2]["name"] = "Lier, Disciple of the Drowned"
    with pytest.raises(ValueError, match="commander cannot also be in the main list"):
        check_deck(parsed)


def test_deck_row_maps_columns_and_merges_the_main_list(parsed):
    row = deck_row(parsed, URL)
    assert row["main_commander"] == "Bruse Tarl" and row["secondary_commander"] == "Thrasios"
    assert row["companion"] == "Jegantha"
    assert row["cards"] == [{"name": "Fire", "qty": 7}, {"name": "Island", "qty": 91}]
    assert row["pilot"] == "Test Player" and row["placement"] == "3-4"
    assert row["event_name"] == "Weekly" and row["event_date"] == "2026-10-09"
    assert row["format"] == "duel_commander" and row["source_url"] == URL


def test_mtgo_league_lists_are_always_first(parsed):
    parsed["event"].update(platform="mtgo", event_kind="league")
    parsed["placement_text"] = "17"
    assert deck_row(parsed, URL)["placement"] == "1"


@pytest.mark.parametrize(
    "change,message",
    [
        (lambda cards: cards[2].update(quantity=89), "got 99"),
        (lambda cards: cards[1].update(name="Bruse Tarl"), "different"),
        (lambda cards: cards[2].update(name="Thrasios", quantity=1), "main list"),
        (lambda cards: cards.append({"zone": "companion", "quantity": 1, "name": "X"}), "at most"),
        (lambda cards: cards[0].update(quantity=2), "one copy"),
        (lambda cards: cards[3].update(quantity=1.5), "whole"),
        (lambda cards: cards[3].update(zone="graveyard"), "section"),
    ],
)
def test_deck_rules_match_the_database(parsed, change, message):
    broken = deepcopy(parsed)
    change(broken["cards"])
    with pytest.raises(ValueError, match=message):
        check_deck(broken)


@pytest.mark.parametrize(
    "card,expected",
    [
        (
            {
                "name": "Demonic Tutor",
                "scryfall_uri": "https://scryfall.com/card/2x2/1/dt?utm_source=api",
            },
            {
                "name": "Demonic Tutor",
                "back_name": None,
                "scryfall_url": "https://scryfall.com/card/2x2/1/dt",
            },
        ),
        (
            {
                "name": "Emeritus of Woe // Demonic Tutor",
                "card_faces": [{"name": "Emeritus of Woe"}, {"name": "Demonic Tutor"}],
            },
            {"name": "Emeritus of Woe", "back_name": "Demonic Tutor", "scryfall_url": None},
        ),
        ({"name": "Fire // Ice"}, {"name": "Fire", "back_name": "Ice", "scryfall_url": None}),
    ],
)
def test_scryfall_card_keeps_front_back_and_page(card, expected):
    assert scryfall_card(card) == expected
