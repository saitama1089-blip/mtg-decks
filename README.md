# Duel Commander data

Three Supabase tables, kept deliberately simple:

| Table | One row per | Columns |
| --- | --- | --- |
| `decks` | MTGTop8 deck | id, source, source_deck_id, main_commander, secondary_commander, companion, pilot, cards (JSON), format, source_url, event_name, event_date, player_count, placement, platform, event_kind, created_at, last_updated |
| `cards` | Card | name (front face), back_name, scryfall_url, first_released_on, created_at, last_updated |
| `bans` | Ban period | id, format, card_name, ban_type (`banned`, `banned_as_commander`, or `banned_as_companion`), banned_on, unbanned_on, source_url, unban_source_url, notes, created_at, last_updated |

Project: `djayrdiyastspmoaqkml`. Source scope: **MTGTop8 Duel Commander only**.
A corrected deck updates its existing row; history is not kept. More card data can be added to
`cards` later as the main project needs it.

`first_released_on` is the release date of the card's first non-digital printing on Scryfall:
the day it became legal in Duel Commander. With `bans`, it tells which decks could have run a
card, so shares count only those (see `staples_with_eras` below).

**Deployment:** this schema replaced the earlier `mtg_decks`/`cards` tables on November 20, 2026
(their data and functions were backed up locally to `data/backup-20261120-old-schema/`).

## Create the tables

Run [supabase/bootstrap.sql](supabase/bootstrap.sql) in the project's SQL Editor, or set the
project's PostgreSQL connection as `SUPABASE_DB_URL` in `.env` (the session-pooler URL) and run:

```bash
python -m dc_importer migrate
```

The script creates all three tables and their RPC functions in one transaction and is safe to rerun.
On its first run it drops the earlier `mtg_decks`/`cards` schema; it refuses to touch a `decks` or
`cards` table that belongs to something else. Normal imports only need the REST secret key.

## Python setup

```powershell
py -3.14 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.lock.txt
python -m pip install --no-deps -e .
# Copy .env.example to .env only if you do not already have a configured .env.
```

Set `SUPABASE_URL` and `SUPABASE_SECRET_KEY` in the ignored `.env`, or in GitHub Actions
variables/secrets. The worker checks that its endpoint belongs to this dedicated project.
It sends opaque secret keys in the `apikey` header. Credentials are never committed or printed.

## MTGTop8 scraper and Actions

[Import MTGTop8 Duel Commander](.github/workflows/mtgtop8-sync.yml) runs daily at 12:17 UTC
and supports **Run workflow** for a manual run. It finds the events from the last 3 days,
fetches every published deck in them, and saves the decks 100 at a time with the
`upsert_decks` RPC. The database decides whether each deck is `inserted`, `updated`, or
`unchanged`, so re-importing a period is always safe. After the decks, it stores the cards they
use that are not in `cards` yet. Events published more than 3 days late need a manual run with
`since`.

The only required repository Actions secret is `SUPABASE_SECRET_KEY`, from this dedicated
project. The project URL/reference are fixed in the workflow. The existing migration workflow
uses a separate database credential and is not needed for scraping.

The [first live Actions run](https://github.com/saitama1089-blip/mtg-decks/actions/runs/44669852550)
successfully imported four lists, including a partner-commander list.
The initial local/Actions pilots populated eight decks and 459 distinct card records across two
events. A repeat local import returned `unchanged`.

```bash
# Preview source parsing, with no database writes or Scryfall requests.
python -m dc_importer scrape --dry-run --max-decks 5

# The scheduled import: every deck from the last 3 days.
python -m dc_importer scrape

# One event.
python -m dc_importer scrape --event-id 94041

# Reimport one day (November 18) only.
python -m dc_importer scrape --since 2026-11-18 --until 2026-11-19

# A complete calendar month, excluding November 1 and later.
python -m dc_importer scrape --since 2026-10-01 --until 2026-11-01 --full-window
```

An ordinary single-window run reads the source for its whole window: one page per
deck, with MTGTop8 requests at least five seconds apart. Monthly runs save their discovery
inventory and completed-month reports as described below. A day is roughly 30 decks (about three
minutes); a month is roughly 900 decks (about 80 minutes). Events are processed oldest first.
If a limit or Ctrl+C stops a run, the report's `resume_since` is the date of the event that was
in progress; rerun with `--since` set to it (and the same `--until`) to continue. Decks that were
already sent come back `unchanged`.

Manual workflow inputs expose the date window, deck cap, event ID, and preview mode. A run with
`since` (or a lookback over 14 days) uses the site's **All YYYY Decks** listing when the
window falls within a single year and that year link is available. This avoids walking
through newer years to reach an older window. Multi-year windows, or years without a source
link, follow **All Commander decks**; otherwise the worker follows the recent listing.

`--full-window` raises the safety caps to 10,000
decks/events, 500 listing pages, 10,000 upstream requests, and 90 minutes. Without it a run
allows 20 listing pages, 500 events, 2,000 decks, 3,000 requests, and 30 minutes. Explicit
limits such as `--max-decks 10` override either preset. These are execution caps, not a claim
about how much data exists. The workflow input `full_window=true` uses the larger caps with
a 180-minute import budget and a 195-minute job timeout, allowing time to finish a busy month.

The report includes elapsed seconds, decks per minute, events and decks found, and the
inserted/updated/unchanged counts. `coverage_complete` is true only when discovery finished and
every deck in the window was sent without errors.

While it runs, the console (or Action log) shows a timestamped line for each listing page,
each event, and each deck as it is fetched, so a new line appears about every five seconds.
Each batch save shows what the database did with its decks, and the card step shows what it
looked up and stored. A progress summary with
the time left follows every few events, and the run ends with totals and, if it stopped early,
the `--since` value to continue from. `--verbose` also shows every request and the wait before it:

```text
09:17:35 [event 2/2] 2026-10-09 MTGO League (#91958): 3 decks, mtgo
09:17:35   deck 1/3 #898323 Aminatou, the Fateshifter by Professor-Rex (place 1): ready (4 waiting to be saved)
09:17:45 Saved 6 decks: 6 new, 0 updated, 0 unchanged
09:17:46 Cards: 39 names used by decks are not in the cards table yet
09:17:47 Cards: stored 39 new cards
```

Card names: decks name every card by its front face, which is also `cards.name`; `back_name`
holds the other face. MTGTop8 writes both faces with one slash (`Fire / Ice`), stored as `Fire`.
A plain name such as `Demonic Tutor` is the card Demonic Tutor and never the back of
`Emeritus of Woe // Demonic Tutor`: Scryfall's answer is only stored if its front name is the
name a deck used.
A name the exact lookup misses gets one retry with Scryfall's fuzzy search. The match is kept
only if it has the same letters and digits (ignoring case, spaces, punctuation, and accents), and
it is stored under the deck's spelling so the deck matches it: MTGTop8's `With Great Power...`
is Scryfall's `With Great Power . . .`. A fuzzy answer that is a different card is reported and
not stored.

The production import workflow runs daily at 06:17 America/El_Salvador (12:17 UTC), checking
the last three days. Local runs and the workflow use the same general entry point,
`import_mtgtop8.py`. Dates are parameters:

```powershell
.\.venv\Scripts\python.exe .\import_mtgtop8.py scrape --help
.\.venv\Scripts\python.exe .\import_mtgtop8.py scrape --since 2026-10-01 --until 2026-11-01 --full-window --report data/october-local-report.json
```

The entry point locates `src/` itself; an editable package installation is not required.
Use the project's virtual-environment Python so dependencies are available. `--help` makes
no requests or database writes. `--until` is exclusive: November 1 includes all of October 31.
Change the dates for any other period, for example `--since 2026-01-01 --until 2027-01-01`.
The final report is saved to `--report`.

To import **all November 2026**, use the dedicated launcher:

```powershell
.\.venv\Scripts\python.exe .\run_november_local.py --check
.\.venv\Scripts\python.exe .\run_november_local.py
```

It imports events from November 1 through November 30 (`--until 2026-12-01`, exclusive),
with a three-hour runtime allowance and a report at `data/november-local-report.json`.
Rerunning safely updates existing decks. To continue a stopped run, pass its reported date,
for example `--since 2026-11-15`. `--dry-run` previews without database writes and saves a
separate `data/november-local-preview-report.json`. `--html-cache data/mtgtop8-pages` is optional.
Events published later can be picked up by rerunning the launcher.

To import all of **2025 in twelve monthly batches with one command**, run locally:

```powershell
.\.venv\Scripts\python.exe .\import_mtgtop8.py scrape --monthly --since 2025-01-01 --until 2026-01-01 --html-cache data/mtgtop8-pages --report data/2025-import.json
```

The worker first discovers **all events in the requested range once**, using the 2025 archive.
The listing is newest first, so discovery walks December back to January, collecting all
2025 events. Each page logs the year, its date range, and the cumulative unique-event count.
After discovery completes it prints the event counts for all twelve months, then imports
January through December. Monthly imports use the saved events and make **no listing scans**.

The full-window limits apply, with a default of 180 minutes **for discovery and for each
month separately**. Explicit limits still override these defaults. The existing
five-second minimum spacing (or a longer robots crawl delay) carries across months. This
command only imports events dated in 2025; existing 2026 rows remain in the database.

`data/2025-import-events.json` is the event inventory: IDs, dates, names, source URLs, and the
next listing page to read. It is saved atomically after each page. A partial inventory is
never used for deck imports. Rerunning the **same command** resumes interrupted discovery
at its next page, or reuses the completed inventory without scanning again. A listing-page
cap requires increasing `--max-pages` to continue beyond that cap.

`data/2025-import.json` is the overall report; `data/2025-import-months/2025-01.json`, etc.
hold individual months. After discovery, reruns skip completed months whose event inventory
still matches, and retry unfinished months from their start. Previously saved decks return
`unchanged`. Keep the inventory and reports to preserve this restart behavior. Reports from
the earlier runner without an inventory fingerprint are rechecked once.

To check for late-published events, add `--refresh-events` to the same monthly command. This
rebuilds discovery and retries months whose event lists changed, while skipping unchanged
completed months. To refresh deck contents for an already completed month, use an ordinary
single-window import. Event and deck dates are checked again before saving; monthly event
totals must equal the unique yearly inventory before overall coverage can be complete.

An upstream failure, execution limit, or incomplete discovery stops the sequence. Individual
bad source lists are recorded while later months continue. The overall command exits with an
error if any month remains incomplete or its card lookup failed. Check `coverage_complete`,
the per-month errors, and `cards_not_found`; unknown card names do not block deck imports.
Overall inserted/updated/unchanged and request counters cover this invocation only, excluding
skipped months and including discovery requests. A dry run (`--dry-run`) writes separate
preview month reports and never marks a month complete; its event inventory can be reused
by the real import. Monthly mode requires both dates and cannot use `--event-id`.

Run this locally: the existing Actions workflow's timeout is intended for a single window.

The equivalent installed-module command for a single window is:

```bash
python -m dc_importer scrape --since 2026-10-01 --until 2026-11-01 --full-window --report data/october-local-report.json
```

`run_october_local.py` wraps the October import. Its progress appears in the console and is
also saved to `data/october-local-*.log`. Run it with the project's Python
(`.\.venv\Scripts\python.exe run_october_local.py`); plain `py` uses a Python without the
dependencies. When it is stopped it prints the command to continue, for example
`.\.venv\Scripts\python.exe run_october_local.py --since 2026-10-15`.

`--html-cache DIR` is optional. It saves fetched pages and reuses them for 24 hours (listing
pages for five minutes), which makes an immediate rerun of the same window fast. Without it,
every run reads the live source.

The worker reads server-rendered HTML, honors the source's robots directives, and spaces
MTGTop8 requests at least five seconds apart. Decks are saved first, without waiting for their
cards. Then `missing_cards` lists every name that `cards` lacks among the decks saved or changed
in the last three days (`CARD_SYNC_DAYS`) and the bans; those are looked up with Scryfall's
collection API (75 names per request) and stored in one `upsert_cards` call. Names Scryfall does
not know are reported and stay listed by `missing_cards`; their decks are still saved. A run
whose card step fails is caught up by the next days' runs. To check every deck instead, or if a
run stopped before its card step more than three days ago, run it on its own at any time:

```powershell
.\.venv\Scripts\python.exe .\import_mtgtop8.py sync-cards
```

Source format and selected deck IDs are checked. A main list plus its one/two commanders
must total 100. Every MTGO league list is stored with placement `1`. Unresolved or
ambiguous names, incomplete lists, and changed layouts are reported as errors for that deck and
never replace an existing valid list; the next run simply tries again.

Each run writes `data/run-report.json` and an Actions summary. Reports are downloadable as
artifacts for 14 days. `success` means every deck in the window was sent; `partial` means a
limit stopped the run (see `resume_since`). Both exit successfully. `error` makes the Action
fail and records the affected IDs or upstream failure. HTTP 403, HTTP 429, and access
challenges stop the run. There is no bypass.

## Banned cards

`bans` holds the Duel Commander ban history, one row per ban period, so analysis can tell
whether a card was legal on an event's date. A card is banned on date D when
`banned_on <= D and (unbanned_on is null or D < unbanned_on)`; the unban date itself is legal.
A card banned, unbanned, and banned again has two rows. Moving between ban types ends one
period and starts another: `banned` (not allowed at all), `banned_as_commander` (allowed in the
99), or `banned_as_companion` (allowed except as companion; introduced 2026-03-30 for Lutri).

History starts in 2024. A card that was already banned before then has `banned_on`
2024-01-01 and the note `banned before 2024`; its real earlier date is not recorded.

The history lives in a reviewed file,
[supabase/seed/duel_commander_bans.csv](supabase/seed/duel_commander_bans.csv), with the
announcement for every change. After a banlist update, edit the file (add the new period, or
fill in `unbanned_on` and `unban_source_url` for an unban) and load it:

```powershell
.\.venv\Scripts\python.exe .\import_mtgtop8.py load-bans
.\.venv\Scripts\python.exe .\import_mtgtop8.py check-bans
```

`load-bans` checks the file (front-face names, dates, no overlapping periods), sends it to the
`upsert_bans` RPC, which decides insert, update, or unchanged for each period, and then stores
any banned card missing from `cards`. `check-bans` is read-only: it compares today's `banned`
cards with Scryfall's Duel Commander legality and exits with an error when they differ, which
usually means an update is missing from the file. `bans_on(p_date)` returns every ban in
effect on a date.

Decks that used a card banned for its slot on their event date (should be none; each one points
to a bad source list or an event that played other rules), from the read-only
`decks_with_banned_cards` RPC:

```powershell
.\.venv\Scripts\python.exe .\import_mtgtop8.py check-banned-decks
.\.venv\Scripts\python.exe .\import_mtgtop8.py check-banned-decks --since 2026-11-01
```

It prints each such deck with its mtgtop8 link and exits with an error when there is any.
`banned` counts in any slot, `banned_as_commander` only as a commander, `banned_as_companion` only
as the companion. Ban names match every spelling decks use for the card (see `cards`), ignoring
case, accents and punctuation.

From 2025-11-24 the file follows duelcommander.org, the list Magic Online and Scryfall use; the
Duel Commander committee split in late 2025 and mtgdc.info published a different list from that
date. See [the research notes](supabase/seed/duel_commander_bans_sources.md).

## First release dates

After storing new cards, every import looks up their first release dates on Scryfall: one
search finds the first printings of about 20 cards (`(!"A" or !"B") not:reprint`, oldest first),
so new cards cost almost nothing. A card first printed digitally gets its earliest non-digital
printing instead; a name only the fuzzy lookup knows (stored under a deck's spelling) is searched
under Scryfall's spelling. Dates are saved every 250 cards, so a run that stops keeps its work. To
fill in every stored card that has no date yet (the one-off backfill after the column was added):

```powershell
.\.venv\Scripts\python.exe .\import_mtgtop8.py sync-release-dates
```

## Inserts and updates

All reads and writes go through RPC functions; the importer never writes to a table directly.

| RPC | What it does |
| --- | --- |
| `upsert_decks(p_decks)` | Saves 1-100 decks in one call and returns each deck's action: `inserted`, `updated`, `unchanged`, or `error` with the reason. One bad deck does not block the others. |
| `upsert_deck(p_deck)` | The same for a single deck. |
| `upsert_cards(p_cards)` | Inserts new cards; updates one only if its back name, Scryfall page or first release date changed. A row without `first_released_on` keeps the stored date. |
| `cards_without_release_date(p_limit)` | Stored cards whose first release date has not been looked up yet. |
| `set_release_dates(p_dates)` | Saves `[{name, first_released_on}]`; names not in `cards` are counted as missing and ignored. |
| `missing_cards(p_updated_since)` | Every card name used by a deck or a ban that is not in `cards` yet. With `p_updated_since` (a timestamp), only decks saved or changed since then are read, through `decks_last_updated`; bans always are. Without it, every deck is read, which takes several seconds and can pass the API's statement timeout on a cold database. |
| `upsert_bans(p_bans)` | Saves ban periods; returns each one's action. Overlapping periods of the same card and ban type are rejected. |
| `bans_on(p_date)` | Every ban in effect on a date. |
| `decks_with_banned_cards(p_since, p_until)` | Read-only. Every deck dated in `[p_since, p_until)` (both optional) that used a card banned for its slot on the event date: `source_deck_id`, `event_date`, `event_name`, `source_url`, `slot` (main, commander or companion), `card_name` (the deck's spelling), `ban_type`, `banned_on`, `unbanned_on` and, when the ban names the card differently, `ban_card_name`. Should return `[]`. |
| `search_commanders(p_query, p_limit)` | Commander sets (one commander, or a partner pair) whose names contain `p_query`, ignoring case, accents and punctuation. At least 3 letters or digits are required. Results are ordered by deck count, at most `p_limit` (1-50, default 20). |
| `commander_staples(p_commanders, p_min_share, p_since, p_until)` | Cards in at least `p_min_share` (default 0.80) of the decks whose commanders are exactly `p_commanders` (one name, or a pair in any order). An optional date window is `[p_since, p_until)`. Basic lands are left out. Returns the deck count, date range, and each card's deck count and share. |
| `list_commander_sets(p_since, p_until)` | Every commander set (one commander, or a partner pair) with its key, display names, deck count and date range, most decks first. An optional date window `[p_since, p_until)` counts only the decks inside it and leaves out sets with none. The database has no color data, so a client uses this to pick the sets of one color identity itself. BrawlAudit also ranks the commanders of each color identity with it, over the last 6 months, 12 months and 2 years. |
| `staples_for_sets(p_keys, p_min_share, p_since, p_until)` | Like `commander_staples`, pooled by deck across 1-200 commander sets (keys from `list_commander_sets`). Also returns each set's deck count. BrawlAudit uses it for its color-identity staples, e.g. all Naya decks. |
| `staples_with_eras(p_commanders, p_keys, p_min_share, p_since, p_until, p_cards)` | `commander_staples` (pass `p_commanders`) or `staples_for_sets` (pass `p_keys`) with fair shares. A card that was not legal for the pool's whole span (banned in the 99 for part of it, or released after its first deck) also gets `window` (only the decks dated inside its latest legal period that has any: since its last unban, until now or the next ban; decks, with_card, share), `eras` (each legal period: before_ban, between_bans, since_unban or since_release, with its decks), `bans` and `released_on`. Staples are chosen by the fair share. `p_cards` (at most 500 names, any spelling) are returned whatever their share, when the pool has decks: one no deck of the pool plays comes back with `decks` 0 and its window, so a card released after most of the decks reads 0 of the decks since its release, not 0 of all. BrawlAudit passes a pasted list's cards. |
| `card_usage_by_month(p_card, p_commanders, p_keys)` | One card's decks by month in a pool, for every month the data covers: `imported_decks` (all decks that month; 0 = not imported), `decks` (the pool's) and `with_card`, plus the card's bans and first release date. The card may be spelled any way; decks match on its front face. |

Read API for other apps (BrawlAudit). Both functions are read-only, and like every function here
they can be called only with a secret key. Example call:
`POST /rest/v1/rpc/commander_staples` with
`{"p_commanders": ["Kefka, Court Mage"], "p_min_share": 0.8}`. Commander matching uses
`name_key` (lowercase, `unaccent`, letters and digits only) and `commander_group_key` (one key per
commander set, pair order ignored). Three indexes serve them:

- `decks_commander_group_covering`, on the commander-set key plus `event_date`, with the two
  commander names included so `list_commander_sets` reads only the index (an index-only scan).
  It replaced `decks_commander_group_date`, which had no names.
- `decks_main_commander_trgm` and `decks_secondary_commander_trgm`, trigram GIN indexes on the
  name keys, for "contains" search.

The migration installs the `unaccent` and `pg_trgm` extensions in the `extensions` schema. If
`unaccent`'s dictionary ever changes, `REINDEX` those three indexes.

```python
card = {"name": "Fire", "back_name": "Ice", "scryfall_url": "https://scryfall.com/card/..."}
supabase.rpc("upsert_cards", {"p_cards": [card]}).execute()
supabase.rpc("upsert_decks", {"p_decks": [deck_row, ...]}).execute()
```

See [tests/fixtures/deck.json](tests/fixtures/deck.json) for a complete deck row. Its `cards` is
the main deck only, as `[{"name": "Island", "qty": 9}, ...]`; commanders and the companion have
their own columns. Card names do not need to exist in `cards` yet; `missing_cards` lists them.

The database checks each deck before saving it: one or two different commanders, main deck plus
commanders exactly 100 cards, and no commander repeated in the main deck. It
merges repeated names and sorts the list, so the same list always compares equal. MTGO league
decks are always stored with placement `1`. `last_updated` changes only when something in the
row actually changed; re-sending an identical deck leaves the row untouched.

## Permissions and verification

RLS is enabled on all three tables. Anonymous/authenticated public clients cannot write or call the
RPCs. Writes and queries run through the server-side `service_role` credential. No extra
application login roles are created. SQL functions use the caller's privileges.

```bash
ruff check .
ruff format --check .
pytest -q
python -m dc_importer build-sql
```

GitHub CI supplies a disposable PostgreSQL 16 instance. It checks that exactly three tables exist,
insert/update/unchanged decisions, per-deck errors inside a batch, league placements, partner
and companion columns, and public access restrictions. Offline scraper tests cover reduced source fixtures, partner and
league parsing, pagination, encoding, rate limits, resume dates, and idempotent repeats.
Local pytest skips integration tests unless `TEST_DATABASE_URL`
points to an empty disposable database. Tests never load fixture rows into Supabase automatically.

`Apply database migrations` is a manual workflow using `SUPABASE_MIGRATION_DB_URL`.
The scheduled importer uses the ordinary REST upsert functions, without running schema migrations.
