import re

import pytest

from dc_importer.http import BudgetReached
from dc_importer.release import batches, exact, first_release_dates, sync_release_dates

# Printings as Scryfall's search returns them: full names, faces, dates, digital or not, and
# whether a printing is a reprint.
PRINTINGS = [
    {"name": "Force of Will", "released_at": "1996-06-10", "reprint": False},
    {"name": "Force of Will", "released_at": "2017-03-17", "reprint": True},
    {"name": "Fire // Ice", "released_at": "2001-06-04", "reprint": False},
    {"name": "Demonic Tutor", "released_at": "1993-08-05", "reprint": False},
    {
        "name": "Emeritus of Woe // Demonic Tutor",
        "card_faces": [{"name": "Emeritus of Woe"}, {"name": "Demonic Tutor"}],
        "released_at": "2026-04-24",
        "reprint": False,
    },
    # First printed on Arena, printed in paper later.
    {"name": "Digital First", "released_at": "2021-08-12", "reprint": False, "digital": True},
    {"name": "Digital First", "released_at": "2022-02-18", "reprint": True},
    {"name": "Arena Only", "released_at": "2023-01-01", "reprint": False, "digital": True},
    {"name": "With Great Power . . .", "released_at": "2025-09-26", "reprint": False},
    {"name": '"Lifetime" Pass Holder', "released_at": "2022-10-07", "reprint": False},
]


class FakeScryfall:
    def __init__(self, budget=100):
        self.queries = []
        self.budget = budget

    def search(self, query, **options):
        if len(self.queries) >= self.budget:
            raise BudgetReached("Test request budget")
        assert options == {"unique": "prints", "order": "released", "dir": "asc"}
        self.queries.append(query)
        names = {n.replace('\\"', '"').lower() for n in re.findall(r'!"((?:[^"\\]|\\.)*)"', query)}

        def matches(card):
            faces = [f["name"] for f in card.get("card_faces", [])] or card["name"].split(" // ")
            return card["name"].lower() in names or any(f.lower() in names for f in faces)

        found = [card for card in PRINTINGS if matches(card)]
        if "not:reprint" in query:
            found = [card for card in found if not card["reprint"]]
        if "-is:digital" in query:
            found = [card for card in found if not card.get("digital")]
        return sorted(found, key=lambda card: card["released_at"])

    def named(self, name):
        fuzzy = {"With Great Power...": "With Great Power . . .", "Force of Wil": "Force of Will"}
        return {"name": fuzzy[name]} if name in fuzzy else None


def test_exact_terms_escape_quotes_and_batches_fit_one_query():
    assert exact('"Lifetime" Pass Holder') == '!"\\"Lifetime\\" Pass Holder"'
    names = [f"Card Number {i:03d}" for i in range(100)]
    groups = list(batches(names))
    assert [name for group in groups for name in group] == names
    assert all(len(" or ".join(exact(name) for name in group)) <= 900 for group in groups)
    assert len(groups) > 1


def test_first_release_dates():
    http = FakeScryfall()
    names = [
        "Force of Will",
        "Fire",  # A split card's front face, as decks write it.
        "Demonic Tutor",  # Its own card, not the back of Emeritus of Woe.
        "Emeritus of Woe",
        "Digital First",
        "Arena Only",
        "With Great Power...",  # Stored under the deck's spelling.
        '"Lifetime" Pass Holder',
        "Force of Wil",  # The fuzzy match is a different spelling of letters: not kept.
    ]
    dates, not_found = first_release_dates(http, names)
    assert dates == {
        "Force of Will": "1996-06-10",
        "Fire": "2001-06-04",
        "Demonic Tutor": "1993-08-05",
        "Emeritus of Woe": "2026-04-24",
        "Digital First": "2022-02-18",
        "With Great Power...": "2025-09-26",
        '"Lifetime" Pass Holder': "2022-10-07",
    }
    assert not_found == ["Arena Only", "Force of Wil"]
    # First printings in one search; the rest of the printings only for the leftovers.
    assert "not:reprint" in http.queries[0]
    assert all("Force of Will" not in query for query in http.queries[1:])


class FakeDatabase:
    def __init__(self, names):
        self.dates = dict.fromkeys(names)
        self.saved = []

    def rpc(self, function, arguments):
        if function == "cards_without_release_date":
            return sorted(name for name, day in self.dates.items() if day is None)
        if function == "set_release_dates":
            self.saved.append(len(arguments["p_dates"]))
            for row in arguments["p_dates"]:
                self.dates[row["name"]] = row["first_released_on"]
            return {"updated": len(arguments["p_dates"]), "unchanged": 0, "missing": 0}
        raise AssertionError(function)


def test_sync_release_dates_saves_as_it_goes(monkeypatch):
    monkeypatch.setattr("dc_importer.release.SAVE_EVERY", 2)
    database = FakeDatabase(["Force of Will", "Fire", "Demonic Tutor", "Arena Only"])
    result = sync_release_dates(FakeScryfall(), database)
    assert result == {
        "release_dates_missing": 4,
        "release_dates_added": 3,
        "release_dates_not_found": ["Arena Only"],
    }
    # Sorted queue: [Arena Only, Demonic Tutor], then [Fire, Force of Will].
    assert database.saved == [1, 2]
    assert sync_release_dates(FakeScryfall(), database)["release_dates_missing"] == 1


def test_a_spent_budget_keeps_the_dates_found_so_far(monkeypatch):
    monkeypatch.setattr("dc_importer.release.SAVE_EVERY", 1)
    database = FakeDatabase(["Demonic Tutor", "Fire", "Force of Will"])
    result = sync_release_dates(FakeScryfall(budget=2), database)
    assert result["release_dates_added"] == 2
    assert "budget" in result["release_dates_error"]
    assert database.dates["Force of Will"] is None


@pytest.mark.parametrize("bad", [None, {"names": []}])
def test_a_bad_queue_response_is_an_error(bad):
    class Broken:
        def rpc(self, function, arguments):
            return bad

    with pytest.raises(ValueError):
        sync_release_dates(FakeScryfall(), Broken())
