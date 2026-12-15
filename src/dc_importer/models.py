"""Shape parsed MTGTop8 decks and Scryfall cards into the `decks` and `cards` table rows."""

import re
import unicodedata
from collections import Counter
from urllib.parse import urlsplit, urlunsplit

ZONES = {"main", "commander", "companion", "sideboard", "maybeboard", "attractions", "stickers"}


def name_key(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).replace("‘", "'").replace("’", "'")
    return " ".join(value.lower().split())


def letters_key(value: str) -> str:
    """Only letters and digits, lowercased, without accents: spelling and spacing ignored."""
    value = unicodedata.normalize("NFKD", value).casefold()
    return "".join(character for character in value if character.isalnum())


# Arena's rebalanced Alchemy cards ("A-Orcish Bowmasters") were never legal in Duel Commander,
# and Arena has since retired them: a list that names one (an old Arena export) plays the
# original card.
ALCHEMY_PREFIX = re.compile(r"^A-(?=\S)")


def card_name(source_name: str) -> str:
    """The `cards.name` a deck refers to: the front face, under its paper name.

    "Fire / Ice" is "Fire"; "A-Orcish Bowmasters" is "Orcish Bowmasters".
    """
    return ALCHEMY_PREFIX.sub("", re.split(r"\s*/+\s*", source_name.strip())[0])


def check_deck(parsed: dict) -> dict:
    """The same list rules the database enforces, so a dry run also catches broken lists."""
    cards = parsed.get("cards")
    if not isinstance(cards, list) or not cards:
        raise ValueError("The deck has no cards")
    for card in cards:
        if card.get("zone") not in ZONES:
            raise ValueError("Each card needs a known section")
        if type(card.get("quantity")) is not int or card["quantity"] <= 0:
            raise ValueError("Card quantities must be positive whole numbers")
        if not isinstance(card.get("name"), str) or not card["name"].strip():
            raise ValueError("Each card needs a name")
    commanders = [c for c in cards if c["zone"] == "commander"]
    keys = Counter(name_key(card_name(c["name"])) for c in commanders)
    if not 1 <= len(commanders) <= 2 or any(c["quantity"] != 1 for c in commanders):
        raise ValueError("Need one or two commanders, one copy each")
    if len(keys) != len(commanders):
        raise ValueError("The two commanders must be different cards")
    if any(c["zone"] == "main" and name_key(card_name(c["name"])) in keys for c in cards):
        raise ValueError("A commander cannot also be in the main list")
    if sum(c["zone"] == "companion" for c in cards) > 1:
        raise ValueError("A deck has at most one companion")
    count = sum(c["quantity"] for c in cards if c["zone"] in {"main", "commander"})
    if count != 100:
        raise ValueError(f"Expected 100 cards including commanders; got {count}")
    return parsed


def deck_row(parsed: dict, source_url: str) -> dict:
    """The `decks` row for a parsed deck, with every card named by its front face."""
    check_deck(parsed)
    cards = parsed["cards"]
    commanders = [card_name(c["name"]) for c in cards if c["zone"] == "commander"]
    companion = next((card_name(c["name"]) for c in cards if c["zone"] == "companion"), None)
    main = Counter()
    for card in cards:
        if card["zone"] == "main":
            main[card_name(card["name"])] += card["quantity"]
    event = parsed["event"]
    league = event["platform"] == "mtgo" and event["event_kind"] == "league"
    return {
        "source": "mtgtop8",
        "source_deck_id": parsed["source_deck_id"],
        "main_commander": commanders[0],
        "secondary_commander": commanders[1] if len(commanders) > 1 else None,
        "companion": companion,
        "pilot": parsed.get("player_name"),
        "cards": [{"name": name, "qty": qty} for name, qty in sorted(main.items())],
        "format": "duel_commander",
        "source_url": source_url,
        "event_name": event["title"],
        "event_date": event["event_date"],
        "player_count": event.get("player_count"),
        # MTGO league lists are all 5-0 finishes, so every one counts as first.
        "placement": "1" if league else parsed.get("placement_text"),
        "platform": event["platform"],
        "event_kind": event["event_kind"],
    }


def scryfall_card(card: dict) -> dict:
    """The `cards` row for a Scryfall card: front name, back name, and Scryfall page."""
    if not isinstance(card, dict) or not card.get("name"):
        raise ValueError("Scryfall card has no name")
    faces = [face["name"] for face in card.get("card_faces", [])] or card["name"].split(" // ")
    url = card.get("scryfall_uri")
    if url:
        url = urlunsplit(urlsplit(url)._replace(query=""))  # drop ?utm_source=api
    return {"name": faces[0], "back_name": " // ".join(faces[1:]) or None, "scryfall_url": url}
