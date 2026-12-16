"""Command line: set up the database (`migrate`, `build-sql`), import decks (`scrape`), fill in
their cards (`sync-cards`) and first release dates (`sync-release-dates`), and keep the ban
history (`load-bans`, `check-bans`, `check-banned-decks`)."""

import argparse
import json
import sys
from pathlib import Path

import psycopg

from .db import build_sql, connect, migrate
from .http import BudgetReached, SourceUnavailable
from .logs import configure_logging


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description="Duel Commander database setup and data writes")
    sub = root.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate", help="Create/update the decks and cards tables and their RPCs")
    sub.add_parser(
        "sync-cards",
        help="Look up and store every card that saved decks use but the cards table lacks",
    )
    sub.add_parser(
        "sync-release-dates",
        help="Look up the first release date of every stored card that lacks one",
    )
    bans = sub.add_parser(
        "load-bans", help="Send the reviewed ban history file to the bans table, then its cards"
    )
    bans.add_argument("--file", type=Path, default=Path("supabase/seed/duel_commander_bans.csv"))
    sub.add_parser(
        "check-bans",
        help="Compare today's banned cards with Scryfall's Duel Commander legality (read-only)",
    )
    banned_decks = sub.add_parser(
        "check-banned-decks",
        help="List decks that used a card banned for its slot on their event date (read-only)",
    )
    banned_decks.add_argument("--since", help="First event date to check, YYYY-MM-DD")
    banned_decks.add_argument("--until", help="Exclusive last event date, YYYY-MM-DD")
    sql = sub.add_parser("build-sql", help="Build the re-runnable SQL Editor setup")
    sql.add_argument("--output", type=Path, default=Path("supabase/bootstrap.sql"))
    scrape = sub.add_parser(
        "scrape",
        help="Send every published MTGTop8 Duel Commander list in a date window to Supabase",
    )
    scrape.add_argument("--report", type=Path, default=Path("data/run-report.json"))
    scrape.add_argument(
        "--html-cache",
        type=Path,
        help="Optional folder that reuses fetched pages for 24 hours (off by default)",
    )
    scrape.add_argument("--lookback-days", type=int, default=3)
    scrape.add_argument("--since", help="Historical discovery start date, YYYY-MM-DD")
    scrape.add_argument("--until", help="Exclusive end date, YYYY-MM-DD")
    scrape.add_argument(
        "--monthly",
        action="store_true",
        help="Discover events once, then import months sequentially; reruns reuse saved progress",
    )
    scrape.add_argument(
        "--refresh-events",
        action="store_true",
        help="With --monthly, rediscover events instead of reusing the saved event inventory",
    )
    scrape.add_argument(
        "--full-window",
        action="store_true",
        help="Use larger archive-import limits; explicit limits still override",
    )
    scrape.add_argument(
        "--max-pages", type=int, help="Listing page cap (default: 20, full window: 500)"
    )
    scrape.add_argument(
        "--max-events", type=int, help="Event cap (default: 500, full window: 10000)"
    )
    scrape.add_argument(
        "--max-decks", type=int, help="Deck cap (default: 2000, full window: 10000)"
    )
    scrape.add_argument(
        "--max-requests", type=int, help="Request cap (default: 3000, full window: 10000)"
    )
    scrape.add_argument(
        "--max-runtime-minutes",
        type=int,
        help="Runtime cap in minutes (default: 30, full window: 90, monthly: 180 per phase/month)",
    )
    scrape.add_argument("--event-id", type=int, action="append")
    scrape.add_argument("--timezone", default="America/El_Salvador")
    scrape.add_argument("--dry-run", action="store_true")
    scrape.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Also log every request and the wait before it",
    )
    return root


def run(args: argparse.Namespace) -> dict:
    if args.command == "scrape":
        if args.refresh_events and not args.monthly:
            raise ValueError("--refresh-events requires --monthly")
        if args.monthly:
            from .monthly import scrape_monthly

            return scrape_monthly(args)
        from .scraper import scrape

        return scrape(args)
    if args.command == "build-sql":
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(build_sql(), encoding="utf-8", newline="\n")
        return {"sql_file": str(args.output)}
    if args.command == "sync-release-dates":
        from .client import data_client
        from .http import PoliteHTTP
        from .release import sync_release_dates

        with data_client() as client:
            # About one search per 20 names, two a second: room for a full backfill.
            return sync_release_dates(PoliteHTTP({}, 5000, 3600), client)
    if args.command == "check-banned-decks":
        from datetime import date

        from .bans import check_banned_decks
        from .client import data_client

        since = date.fromisoformat(args.since) if args.since else None
        until = date.fromisoformat(args.until) if args.until else None
        with data_client() as client:
            return check_banned_decks(client, since, until)
    if args.command in {"sync-cards", "load-bans", "check-bans"}:
        from .bans import check_bans, load_bans
        from .catalog import sync_cards
        from .client import data_client
        from .http import PoliteHTTP

        with data_client() as client:
            if args.command == "check-bans":
                return check_bans(PoliteHTTP({}, 100, 300), client)
            result = load_bans(client, args.file) if args.command == "load-bans" else {}
            return {**result, **sync_cards(PoliteHTTP({}, 1000, 600), client)}
    with connect() as conn:
        return {"applied": migrate(conn)}


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    configure_logging(getattr(args, "verbose", False))
    try:
        result = run(args)
    except KeyboardInterrupt:
        message = (
            "Stopped. Rerun the same command to retry unfinished months."
            if getattr(args, "monthly", False)
            else "Stopped. See the run report for resume_since."
        )
        print(message, file=sys.stderr)
        return 130
    except (ValueError, OSError, KeyError, BudgetReached, SourceUnavailable) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except psycopg.Error as exc:
        # Server diagnostics contain the SQL error, never connection credentials.
        print(f"Database error: {exc.diag.message_primary or exc.sqlstate}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, default=str))
    if args.command == "scrape":
        if args.monthly:
            return 0 if result["status"] == "success" else 1
        return 1 if result["status"] == "error" else 0
    if args.command == "check-bans":
        return 0 if result["matches"] else 1
    if args.command == "check-banned-decks":
        return 0 if result["clean"] else 1
    if args.command == "load-bans":
        return 1 if result["failed"] else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
