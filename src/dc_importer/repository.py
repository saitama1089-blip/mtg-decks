"""Send deck rows to the `upsert_decks` RPC, which decides insert, update, or unchanged."""

from .client import rpc


def upsert_decks(client, rows: list[dict]) -> list[dict]:
    """Return one {"source_deck_id", "action"[, "error"]} result per row, in order."""
    results = []
    for offset in range(0, len(rows), 100):
        response = rpc(client, "upsert_decks", {"p_decks": rows[offset : offset + 100]})
        if not isinstance(response, dict) or not isinstance(response.get("decks"), list):
            raise ValueError("Supabase returned an invalid upsert_decks response")
        results.extend(response["decks"])
    return results
