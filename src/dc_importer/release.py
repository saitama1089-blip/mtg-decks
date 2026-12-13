"""First release dates: the day each stored card became legal in Duel Commander.

That is the release date of the card's first non-digital printing on Scryfall. Arena-only and
MTGO-only printings (Scryfall's `digital`) don't make a card legal in paper or on MTGO events.
"""

from .client import rpc
from .http import BudgetReached, SourceUnavailable
from .logs import log
from .models import letters_key

# Characters of quoted names per search. Scryfall's query limit isn't published; this keeps
# each URL short (about 20-25 names) while saving most of the 2-requests-a-second budget.
QUERY_CHARACTERS = 900
# Names per saved batch, so a stopped run keeps what it already found.
SAVE_EVERY = 250
ORDER = {"unique": "prints", "order": "released", "dir": "asc"}


def exact(name: str) -> str:
    """Scryfall's exact-name term. It matches a card's full name or any face's name."""
    return '!"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def batches(names: list[str]):
    """Groups of names whose quoted terms fit in one query."""
    group, size = [], 0
    for name in names:
        term = len(exact(name)) + 4  # " or "
        if group and size + term > QUERY_CHARACTERS:
            yield group
            group, size = [], 0
        group.append(name)
        size += term
    if group:
        yield group


def front_key(card: dict) -> str:
    """The letters of a Scryfall card's front face: how decks and `cards` name it."""
    faces = [face["name"] for face in card.get("card_faces", [])] or card["name"].split(" // ")
    return letters_key(faces[0])


def earliest(cards: list[dict], wanted: dict[str, str], *, paper_only: bool) -> dict[str, str]:
    """{wanted name: earliest release date} among `cards`, matched on the front face.

    A card that is only a back face of another ("Demonic Tutor" on "Emeritus of Woe") never
    matches, as in the card catalog.
    """
    found: dict[str, str] = {}
    for card in cards:
        name = wanted.get(front_key(card))
        released = card.get("released_at")
        if not name or not released or (paper_only and card.get("digital")):
            continue
        if name not in found or released < found[name]:
            found[name] = released
    return found


def search_dates(http, names: list[str], *, first_print: bool) -> dict[str, str]:
    """Earliest non-digital release date per name, searching in batches.

    first_print: search only first printings (`not:reprint`), one result or a few per card.
    Otherwise search every non-digital printing, for cards first printed digitally.
    """
    dates: dict[str, str] = {}
    for group in batches(names):
        wanted = {letters_key(name): name for name in group}
        terms = " or ".join(exact(name) for name in group)
        query = f"({terms}) not:reprint" if first_print else f"({terms}) -is:digital"
        dates.update(earliest(http.search(query, **ORDER), wanted, paper_only=True))
    return dates


def first_release_dates(http, names: list[str]) -> tuple[dict[str, str], list[str]]:
    """Look up first release dates. Returns ({name: YYYY-MM-DD}, names with no date).

    1. First printings, in batches. Most cards end here.
    2. Cards whose first printing was digital: their earliest non-digital printing.
    3. Names Scryfall's exact search doesn't know (stored under a deck's spelling, such as
       "With Great Power..."): its fuzzy match, kept only when the letters are the same.
    """
    dates = search_dates(http, names, first_print=True)
    rest = [name for name in names if name not in dates]
    if rest:
        dates.update(search_dates(http, rest, first_print=False))
    renamed: dict[str, str] = {}
    for name in [name for name in names if name not in dates]:
        card = http.named(name)
        if card and letters_key(card["name"].split(" // ")[0]) == letters_key(name):
            renamed[card["name"].split(" // ")[0]] = name
    if renamed:
        found = search_dates(http, list(renamed), first_print=True)
        missing = [scryfall for scryfall in renamed if scryfall not in found]
        if missing:
            found.update(search_dates(http, missing, first_print=False))
        dates.update({renamed[scryfall]: day for scryfall, day in found.items()})
    return dates, [name for name in names if name not in dates]


def sync_release_dates(http, client) -> dict:
    """Fill in first_released_on for every stored card that lacks it. Returns what happened.

    Saves every SAVE_EVERY names, so a request or time budget that runs out keeps the dates
    found so far; the next run continues with the rest.
    """
    names = rpc(client, "cards_without_release_date", {})
    if not isinstance(names, list):
        raise ValueError("Supabase returned an invalid cards_without_release_date response")
    result = {
        "release_dates_missing": len(names),
        "release_dates_added": 0,
        "release_dates_not_found": [],
    }
    if not names:
        log.info("Release dates: every stored card has one")
        return result
    log.info("Release dates: %d cards need their first release date", len(names))
    try:
        for offset in range(0, len(names), SAVE_EVERY):
            chunk = names[offset : offset + SAVE_EVERY]
            log.info("  Scryfall: release dates for cards %d-%d", offset + 1, offset + len(chunk))
            dates, not_found = first_release_dates(http, chunk)
            if dates:
                rows = [{"name": name, "first_released_on": day} for name, day in dates.items()]
                rpc(client, "set_release_dates", {"p_dates": rows})
            result["release_dates_added"] += len(dates)
            result["release_dates_not_found"].extend(not_found)
    except (BudgetReached, SourceUnavailable) as error:
        result["release_dates_error"] = str(error)
        log.warning("Release dates stopped: %s. The next run continues.", error)
    log.info("Release dates: stored %d", result["release_dates_added"])
    if result["release_dates_not_found"]:
        log.warning(
            "Release dates: Scryfall has no non-digital printing for %d names: %s",
            len(result["release_dates_not_found"]),
            ", ".join(result["release_dates_not_found"][:20]),
        )
    return result
