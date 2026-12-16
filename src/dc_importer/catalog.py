"""After decks are saved: find card names missing from `cards`, look them up, and store them."""

from datetime import datetime

from .client import rpc
from .logs import log
from .models import letters_key, scryfall_card


def sync_cards(http, client, updated_since: datetime | None = None) -> dict:
    """Store every card that decks or bans use but `cards` lacks. Returns what happened.

    With `updated_since`, only decks saved or changed since then are checked (bans always are),
    which keeps the importer's call cheap; without it, every deck is (`sync-cards`).

    Names are front faces, so "Demonic Tutor" is looked up as itself and can never be stored as
    the back of "Emeritus of Woe // Demonic Tutor": Scryfall's answer must have that front name.

    A name the exact lookup misses gets one fuzzy retry. It is kept only when Scryfall's card has
    the same letters and digits (so "With Great Power..." matches "With Great Power . . ." but a
    different card never does), and it is stored under the deck's spelling so the deck matches.
    """
    arguments = {"p_updated_since": updated_since.isoformat()} if updated_since else {}
    scope = (
        f"bans or decks saved since {updated_since:%Y-%m-%d}" if updated_since else "decks or bans"
    )
    missing = rpc(client, "missing_cards", arguments)
    if not isinstance(missing, list):
        raise ValueError("Supabase returned an invalid missing_cards response")
    result = {
        "cards_missing": len(missing),
        "cards_added": 0,
        "cards_fuzzy": [],
        "cards_not_found": [],
    }
    if not missing:
        log.info("Cards: every card used by %s is already stored", scope)
        return result
    log.info("Cards: %d names used by %s are not in the cards table yet", len(missing), scope)
    wanted = set(missing)
    found = {}
    for offset in range(0, len(missing), 75):
        chunk = missing[offset : offset + 75]
        log.info("  Scryfall: looking up names %d-%d", offset + 1, offset + len(chunk))
        response = http.collection(chunk)
        if not isinstance(response.get("data"), list):
            raise ValueError("Scryfall returned an invalid collection response")
        for card in response["data"]:
            row = scryfall_card(card)
            if row["name"] in wanted:
                found[row["name"]] = row
            else:
                log.debug("    Scryfall answered with %r, not an exact name", card["name"])
    for name in sorted(wanted - set(found)):
        card = http.named(name)
        if not card:
            continue
        row = scryfall_card(card)
        if letters_key(row["name"]) != letters_key(name):
            log.warning(
                "  Scryfall's closest match for %r is %r, a different card; not stored",
                name,
                card["name"],
            )
            continue
        found[name] = {**row, "name": name}
        result["cards_fuzzy"].append({"name": name, "scryfall_name": card["name"]})
        log.info("  Scryfall fuzzy match: %r is %r", name, card["name"])
    rows = list(found.values())
    for offset in range(0, len(rows), 2000):
        rpc(client, "upsert_cards", {"p_cards": rows[offset : offset + 2000]})
    result["cards_added"] = len(rows)
    result["cards_not_found"] = sorted(wanted - set(found))
    log.info("Cards: stored %d new cards", len(rows))
    if result["cards_not_found"]:
        log.warning(
            "Cards: Scryfall does not know %d names (their decks are saved; the names stay "
            "listed by missing_cards): %s",
            len(result["cards_not_found"]),
            ", ".join(result["cards_not_found"][:20]),
        )
    return result
