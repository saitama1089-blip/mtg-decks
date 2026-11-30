# Duel Commander banlist history, 2024-01-01 to 2026-11-20: research notes

Sources and reasoning behind `duel_commander_bans.csv` (same folder). Compiled 2026-11-20.

**Added after this research (final file: 298 rows):**
- The 170 category bans that section 7 originally left out are now rows, so the file is the
  complete list and `check-bans` can compare it with Scryfall exactly. Conspiracies (25), ante
  cards (9), the 7 offensive cards, Chaos Orb, Falling Star, and Shahrazad start 2024-01-01
  ("banned before 2024"); the 126 sticker and Attraction cards start 2024-05-27, the date of
  that category ban. The card list comes from Scryfall's `banned:duel`; the categories match
  the official list's wording.
- Lutri, the Spellchaser has a `banned_as_companion` row from 2026-03-30 (a third `ban_type`).
- Result: the 250 cards still `banned` equal Scryfall's `banned:duel`, and the 27 still
  `banned_as_commander` equal Scryfall's `restricted:duel` (checked 2026-11-20).

The sections below describe the research as originally done (127 rows).

## 1. Summary

- 127 rows: 86 `banned` (80 open, 6 closed) and 41 `banned_as_commander` (27 open, 14 closed).
- 106 cards were on the list on 2024-01-01: 77 `banned` and 29 `banned_as_commander`.
- 20 announcements were found on duelcommander.org in the window. 14 of them change the per-card lists.
- **Cross-check 1 (replay against the official list): PASS.** Replaying every change from the 2024-01-01 list gives exactly today's official list (80 banned, 27 banned as commander). It also matches every archived snapshot of the official list from 2024-01-10 to 2025-11-17, with no mismatches. Section 5 lists the only exceptions, which are explained site glitches and the rival list after the split.
- **Cross-check 2 (Scryfall): PASS.** All 80 open `banned` cards are `banned` on Scryfall. Scryfall's 170 other `banned:duel` cards all fall in structural categories that this CSV leaves out on purpose (section 7). `restricted:duel` returns exactly the 27 open `banned_as_commander` cards.
- **Scryfall does distinguish "banned as commander".** It reports these cards as `legalities.duel = "restricted"`, not `"banned"`.

## 2. Governance split in 2025 (read this first)

In about October 2025 the Duel Commander Committee split into two groups, each publishing its own banlist.

- **mtgdc.info**, the older official site, stayed under William Pinaud ("DocFX"). He posted "Committee Structure Reset", saying he had removed the other members:
  - https://web.archive.org/web/20251006125714/https://www.mtgdc.info/about-us/committee-structure-reset
- **duelcommander.org** was launched by the majority of the Committee:
  - Their statement on the split: https://web.archive.org/web/20251125024649/https://www.duelcommander.org/situation
  - Background summary: https://mtg.wiki/page/Duel_Commander, section "Governance Split".
- **Magic Online follows duelcommander.org.** MTGO's weekly announcement of 2025-11-25 calls that site "a single source of truth for format updates". It applied the duelcommander.org change of 2025-11-24 (Breya unbanned as commander, Nadu fully banned).
  - https://www.mtgo.com/news/mtgo112525
- **The two lists are identical up to 2025-09-29 and diverge from 2025-11-24.**

The CSV follows **duelcommander.org**, as the task asks, and that is also the list MTGO and Scryfall use.

For reference, the mtgdc.info list after the split is not used in the CSV:
- **mtgdc.info, 2025-11-24.** It is a different announcement from the duelcommander.org one of the same date.
  - Banned: Deadpool, Trading Card and Nadu, Winged Wisdom.
  - Made legal: Force of Will, Humility, Imperial Seal, Blood Moon, Back to Basics, Price of Progress, Wasteland, Cavern of Souls, Field of the Dead, Genesis Storm, Rain of Filth, Emrakul, the Aeons Torn, Najeela, the Blade-Blossom, Krark, the Thumbless and Geist of Saint Traft.
  - Breya was *not* unbanned.
  - Its banlist page listed Deadpool as "banned as a commander only" on 2025-11-26 and as fully banned by 2026-01-27.
  - https://web.archive.org/web/20251125022731/https://www.mtgdc.info/announcements/2025/november-24-2025
- **mtgdc.info, 2026-01-26.** No card changes. It announced that from 2026-03-03 the banlist would be "banned" and replaced by a points-based system, later shown under the name "AeonShift" on mtgdc.info.
  - https://web.archive.org/web/20260127050230/https://www.mtgdc.info/announcements/2026/january-26-2026
  - The mtgdc.info banlist page was still online in July 2026 but was no longer kept in step with duelcommander.org.

## 3. Source for the 2024-01-01 list

- **Main source:** Wayback snapshot of the official banlist page (mtgdc.info) taken 2024-01-10.
  - https://web.archive.org/web/20240110182226/https://www.mtgdc.info/banned-restricted
- **Second snapshot:** taken 2023-12-18. Its lists are identical to the 2024-01-10 ones.
  - https://web.archive.org/web/20231218003926/https://www.mtgdc.info/banned-restricted
- **No change in between:** the only announcement between the two snapshots is 2024-01-29, and it made no changes.
- **Last change before 2024:** November 2023 banned Lotus Petal and Rain of Filth, so both are already on the 2024-01-01 list.

**Section 3, "Restricted cards (banned as a commander only)", 29 cards:** Akiri, Line-Slinger; Arahbo, Roar of the World; Ardenn, Intrepid Archaeologist; Asmoranomardicadaistinaculdacar; Baral, Chief of Compliance; Breya, Etherium Shaper; Derevi, Empyrial Tactician; Dihada, Binder of Wills; Edgar Markov; Edric, Spymaster of Trest; Emry, Lurker of the Loch; Esior, Wardwing Familiar; Geist of Saint Traft; Inalla, Archmage Ritualist; Krark, the Thumbless; Minsc & Boo, Timeless Heroes; Najeela, the Blade-Blossom; Oloro, Ageless Ascetic; Omnath, Locus of Creation; Prime Speaker Vannifar; Rofellos, Llanowar Emissary; Shorikai, Genesis Engine; Tasigur, the Golden Fang; Thrasios, Triton Hero; Urza, Lord High Artificer; Vial Smasher the Fierce; Winota, Joiner of Forces; Yuriko, the Tiger's Shadow; Zurgo Bellstriker.

**Section 4, "Individually banned cards", 77 cards:** see the CSV rows with `banned_on = 2024-01-01` and `ban_type = banned`. The ones that later changed are Hogaak, Arisen Necropolis; Loyal Retainers; Lutri, the Spellchaser; Necrotic Ooze; Polymorph; and Trazyn the Infinite.

## 4. Every banlist update found (2024-01-01 to 2026-11-20)

- **Effective dates.** No announcement gives an effective date separate from its publication date. Announcements are published on Mondays at 8 PM Paris time. The CSV uses the announcement date and says so in `notes`. MTGO may apply a change a day or more later; the 2025-11-24 change, for example, went live on MTGO on 2025-11-25.
- **Columns in the table below:**
  - **duelcommander.org URL:** the current official copy, used as `source_url` in the CSV.
  - **Original:** the mtgdc.info Wayback copy, for announcements before the split. Its card changes are the same as the duelcommander.org copy.

| Date | duelcommander.org URL | Original (mtgdc.info, Wayback) | Changes |
|---|---|---|---|
| 2024-01-29 | https://www.duelcommander.org/announcements/2024/01/29/ | https://web.archive.org/web/20240213095833/https://www.mtgdc.info/announcements/2024/january-2024-rules-bannedrestricted-update | No changes |
| 2024-03-25 | https://www.duelcommander.org/announcements/2024/03/25/ | https://web.archive.org/web/20240326020141/https://www.mtgdc.info/announcements/2024/march-2024-rules-bannedrestricted-update | Raffine, Scheming Seer: banned as commander |
| 2024-05-27 | https://www.duelcommander.org/announcements/2024/05/27/ | https://web.archive.org/web/20240527210848/https://www.mtgdc.info/announcements/2024/may-2024-rules-bannedrestricted-update | Eris, Roar of the Storm: banned as commander. Also every card that brings a sticker or an Attraction into the game is banned (structural, not in the CSV) |
| 2024-06-09 | https://www.duelcommander.org/announcements/2024/06/09/ | https://web.archive.org/web/20240623120931/https://www.mtgdc.info/announcements/2024/june-9-2024-announcementupdate | Schedule only: out-of-schedule announcements allowed on any Monday at 8 PM Paris time. No card changes |
| 2024-06-17 | https://www.duelcommander.org/announcements/2024/06/17/ | https://web.archive.org/web/20240617192821/https://www.mtgdc.info/announcements/2024/june-17-2024-announcementupdate | Out of schedule, after Modern Horizons 3. Ajani, Nacatl Pariah and Nadu, Winged Wisdom: banned as commander |
| 2024-07-22 | https://www.duelcommander.org/announcements/2024/07/22/ | https://web.archive.org/web/20240806065232/https://www.mtgdc.info/announcements/2024/july-22-2024-announcementupdate | Moved up from 2024-07-29 for the MTGO launch. Old Stickfingers: banned as commander. Ardenn, Intrepid Archaeologist and Thrasios, Triton Hero: legal (were banned as commander). Polymorph: legal (was banned) |
| 2024-09-16 | https://www.duelcommander.org/announcements/2024/09/16/ | https://web.archive.org/web/20240930233411/https://www.mtgdc.info/announcements/2024/september-16-2024-announcementupdate | Committee reorganization only. No card changes |
| 2024-09-30 | https://www.duelcommander.org/announcements/2024/09/30/ | https://web.archive.org/web/20240930203852/https://www.mtgdc.info/announcements/2024/september-30-2024-announcementupdate | Tamiyo, Inquisitive Student: banned as commander |
| 2024-11-25 | https://www.duelcommander.org/announcements/2024/11/25/ | https://web.archive.org/web/20241205233919/https://www.mtgdc.info/announcements/2024/november-25-2024-announcementupdate | No changes |
| 2025-01-27 | https://www.duelcommander.org/announcements/2025/01/27/ | https://web.archive.org/web/20250127191850/https://www.mtgdc.info/announcements/2025/january-27-2025 | Ezio Auditore da Firenze: banned as commander. Balance, Reanimate and White Plume Adventurer: banned. Akiri, Line-Slinger: legal (was banned as commander) |
| 2025-03-31 | https://www.duelcommander.org/announcements/2025/03/31/ | https://web.archive.org/web/20250331231555/https://www.mtgdc.info/announcements/2025/march-31-2025 | No changes |
| 2025-05-26 | https://www.duelcommander.org/announcements/2025/05/26/ | https://web.archive.org/web/20250805135359/https://www.mtgdc.info/announcements/2025/may-26-2025 | Invert Polarity: banned. Experimental: Zurgo Bellstriker legal (was banned as commander), and Hogaak, Arisen Necropolis "now restricted", meaning it moved from banned to banned as commander |
| 2025-07-28 | https://www.duelcommander.org/announcements/2025/07/28/ | https://web.archive.org/web/20250728184821/https://www.mtgdc.info/announcements/2025/july-28-2025 | Blood Moon, Dark Ritual, Force of Will and Underworld Breach: banned. Rule change: legendary Spacecraft and Vehicles may be commanders |
| 2025-09-29 | https://www.duelcommander.org/announcements/2025/09/29/ | https://web.archive.org/web/20250929193351/https://www.mtgdc.info/announcements/2025/september-29-2025 | Experimental: Asmoranomardicadaistinaculdacar, Baral, Chief of Compliance, Esior, Wardwing Familiar and Rofellos, Llanowar Emissary legal (were banned as commander). Loyal Retainers legal (was banned) |
| 2025-11-24 | https://www.duelcommander.org/announcements/2025/11/24/ | (after the split; mtgdc.info published a *different* announcement, see section 2) | Nadu, Winged Wisdom: moved from banned as commander to banned. Experimental: Breya, Etherium Shaper legal (was banned as commander) |
| 2026-01-26 | https://www.duelcommander.org/announcements/2026/01/26/ | (after the split) | Rograkh, Son of Rohgahh: banned as commander. Experimental: Tasigur, the Golden Fang legal (was banned as commander). Trazyn the Infinite and Necrotic Ooze legal (were banned) |
| 2026-03-30 | https://www.duelcommander.org/announcements/2026/03/30/ | (after the split) | New category "Banned as Companion Only". Lutri, the Spellchaser moved there from banned, so it is now legal as commander and in the main deck |
| 2026-05-25 | https://www.duelcommander.org/announcements/2026/05/25/ | (after the split) | Experimental: Emry, Lurker of the Loch, Najeela, the Blade-Blossom and Winota, Joiner of Forces legal (were banned as commander) |
| 2026-07-27 | https://www.duelcommander.org/announcements/2026/07/27/ | (after the split) | Spider-Man 2099, Lumra, Bellow of the Woods and The Fantasticar: banned as commander |
| 2026-09-28 | https://www.duelcommander.org/announcements/2026/09/28/ | (after the split) | No banlist changes. Mystery Booster Commander Edition cards become legal on 2027-01-01, a release-legality matter, not a ban |

Index pages:
- https://www.duelcommander.org/announcements/archives/
- Banlist: https://www.duelcommander.org/banlist/ (page `dateModified` 2026-07-27)

No announcement was found after 2026-09-28. The next scheduled one is the last Monday of November 2026, 2026-11-30, which is after the cutoff.

## 5. Cross-check 1: replay against the official lists (PASS)

**Method.** I started from the 2024-01-01 list, applied every change in date order, and compared the result with the parsed official list at each archived date. That covers 23 mtgdc.info snapshots from 2023-12-18 to 2026-07-16, 11 duelcommander.org snapshots with lists from 2025-10-27 to 2026-08-27, and the live page fetched 2026-11-20.

- **Live duelcommander.org/banlist on 2026-11-20:** exact match in both sections, 80 banned and 27 banned as commander.
- **mtgdc.info snapshots, 2023-12-18 to 2025-11-17 (18 snapshots):** exact match in both sections. The 2023-12-18 snapshot is compared against the 2024-01-01 state. Each change shows up between the snapshots before and after its announcement date.
- **mtgdc.info snapshots from 2025-11-26 on:** do not match, as expected, because this is the rival list (section 2).
- **duelcommander.org mismatches, both explained and both temporary:**
  1. **Snapshot 2025-10-27, the site's first banlist capture:** Comet, Stellar Pup and Maddening Hex are missing from "Banned".
     - Both are on every mtgdc.info list through 2025-11-17.
     - Both are back on duelcommander.org by 2025-11-25.
     - No announcement ever unbanned them.
     - I treat this as a site omission and keep both continuously banned (flagged in `notes`).
  2. **Snapshot 2025-11-25, the day after the announcement:** Nadu is listed in both "Banned" and "Banned as commander". By 2025-11-29 it appears only under "Banned". I treat this as a page-update lag.
- **Display-name differences on the official page, normalized in the CSV:**
  - "Ajani, Nacatl Pariah // Ajani, Nacatl Avenger" becomes "Ajani, Nacatl Pariah".
  - "Lumra, bellow of the woods" becomes "Lumra, Bellow of the Woods".
  - The "Recently Unbanned" box shows "Add to Deck Najeela, the Blade-Blossom", an HTML glitch.

## 6. Cross-check 2: Scryfall (PASS)

**Queries run on 2026-11-20:**
- `https://api.scryfall.com/cards/search?q=banned%3Aduel` (2 pages, 250 cards)
- `https://api.scryfall.com/cards/search?q=restricted%3Aduel` (27 cards)
- `/cards/named` and `/cards/collection` for individual cards

**Card names.** All 125 distinct card names in the CSV resolve exactly to Scryfall Oracle names. Ajani is the front face only.

**Banned cards.** All 80 open `banned` CSV cards are `banned` on Scryfall. None is missing. Scryfall has 170 more `banned:duel` cards, every one of them a structural ban:

| Group | Cards |
|---|---|
| Attraction-related | 41 |
| Cards that put stickers on things | 37 |
| Sticker sheets | 48 |
| Conspiracies | 25 |
| Ante cards (Amulet of Quoz, Bronze Tablet, Contract from Below, Darkpact, Demonic Attorney, Jeweled Bird, Rebirth, Tempest Efreet, Timmerian Fiends) | 9 |
| Dexterity cards (Chaos Orb, Falling Star) | 2 |
| Shahrazad | 1 |
| Cards Wizards of the Coast marked offensive (Cleanse, Crusade, Imprison, Invoke Prejudice, Jihad, Pradesh Gypsies, Stone-Throwing Devils) | 7 |

The official page lists all of these under "Structurally Banned" or "Banned for Offensive Content".

**Banned as commander.** Scryfall shows these as `legalities.duel = "restricted"`, not `"banned"`. The `restricted:duel` set of 27 cards equals the CSV's 27 open `banned_as_commander` cards exactly. Spot checks with `/cards/named?exact=` all returned `restricted`: Raffine, Spider-Man 2099, Lumra, The Fantasticar, Rograkh, Hogaak, Ajani, Yuriko, Old Stickfingers and Ezio.

**Unbanned cards.** All 18 cards unbanned in the window are `legal` on Scryfall now: Akiri, Ardenn, Asmoranomardicadaistinaculdacar, Baral, Breya, Emry, Esior, Loyal Retainers, Lutri, Najeela, Necrotic Ooze, Polymorph, Rofellos, Tasigur, Thrasios, Trazyn, Winota and Zurgo.

**Lutri.** Scryfall shows Lutri as `legal`. It has no way to express "banned as companion".

**Deadpool.** Scryfall shows Deadpool, Trading Card as `legal` in duel, which agrees with duelcommander.org and disagrees with the mtgdc.info rival list.

## 7. Scope decisions: what is not in the CSV

- **Structural and category bans.** Gold-, silver- and acorn-bordered cards, square-cornered cards, ante, Conspiracies, dexterity cards, Shahrazad, digital-only cards, cards Wizards marked offensive, and sticker/Attraction cards. The sticker/Attraction ban was added on 2024-05-27; before that, Wizards had banned these cards in Legacy, Vintage and Pauper on 2024-05-13. None of these are per-card committee decisions, so they are left out to keep the CSV to the two lists. The 7 offensive-content cards are named individually on the official page and could be added as `banned` rows with `banned_on = 2024-01-01` if wanted.
- **"Banned as Companion Only".** This third category was created on 2026-03-30. Its only card is Lutri, the Spellchaser. It has no `ban_type` value in the requested schema. Lutri's `banned` row ends on 2026-03-30 with a note.

## 8. The pointers given in the task, checked

| Pointer | Finding |
|---|---|
| Breya, Etherium Shaper unbanned in 2025 | **Confirmed**: 2025-11-24, experimental, by duelcommander.org. The rival mtgdc.info announcement of the same date did *not* unban Breya. "Banned as commander since 2017" is **not verified**: I did not research dates before 2024, and Breya is recorded as "banned before 2024". |
| May 2026: Emry, Najeela and Winota taken off the banned-as-commander list | **Confirmed**: 2026-05-25, experimental. The announcement text says Emry was banned in Nov 2019, Najeela in 2019 and Winota in 2021. |
| July 2026: Spider-Man 2099, Lumra and The Fantasticar banned as commander | **Confirmed**: 2026-07-27. |
| Rograkh, Son of Rohgahh banned as commander in January 2025 | **Incorrect: the ban was 2026-01-26.** The 2025-01-27 announcement banned Ezio, Balance, Reanimate and White Plume Adventurer. The banlist snapshots show Rograkh appearing between 2025-12-08 and 2026-01-29. The 2026-01-26 text refers back to the July 2025 bans. |
| Tasigur, Trazyn and Necrotic Ooze unbanned | **Confirmed**: 2026-01-26, experimental. Tasigur had been banned as commander; Trazyn and Necrotic Ooze had been fully banned. |

## 9. Uncertain or flagged rows, and conflicts with secondary sources

1. **Effective dates (all rows that have an announcement date).** The official announcements never state a separate effective date, so the announcement date is used. MTGO may apply changes later; it applied the 2025-11-24 change on 2025-11-25.
2. **Hogaak, Arisen Necropolis, 2025-05-26.** The announcement only says "now restricted", under "Experimental changes".
   - I read this as a move from banned to banned as commander, which closes one row and opens another.
   - This reading is confirmed three ways: the mtgdc.info page of 2025-06-21 moves Hogaak from section 4 to section 3; duelcommander.org lists it under "Banned as Commander only"; and Scryfall shows it as `restricted`.
   - Because the change was experimental, it could be reversed later. As of 2026-11-20 it has not been.
3. **Comet, Stellar Pup and Maddening Hex.** These are missing from the duelcommander.org snapshot of 2025-10-27 with no announcement. They are treated as continuously banned (section 5).
4. **Nadu, Winged Wisdom.** The page briefly listed it in both sections on 2025-11-25. The CSV uses a clean move on 2025-11-24.
5. **Which list is official after the split.** From 2025-11-24 the CSV follows duelcommander.org, as the task says, and MTGO and Scryfall agree. A dataset that follows mtgdc.info would differ from 2025-11-24 onward (section 2).
6. **Original announcements and the duelcommander.org copies.** duelcommander.org re-published the announcements from before the split with re-formatted, partly rewritten text. Their card changes match the mtgdc.info originals exactly for every 2024–2025 announcement I compared.
7. **Draftsim** (https://draftsim.com/mtg-duel-commander-banlist/, "last updated July 27, 2026") conflicts with the official sources in three ways:
   - It says "eight cards total have been unbanned since 2025, seven commanders and one Necrotic Ooze". The official record has 14 cards unbanned from 2025 on, plus Hogaak moving lists and Lutri moving to companion-only.
   - It says there are "twenty-four" banned-as-commander cards but lists 27.
   - It attributes AeonShift to the departing members. The primary sources show the AeonShift/points announcement on mtgdc.info, DocFX's side.
   - Its current lists themselves match the official lists.
8. **mtg.wiki** (https://mtg.wiki/page/Duel_Commander) lists "Arahbo, Roar of the Wild" and "Sensei's Diving Top". These are typos for Arahbo, Roar of the World and Sensei's Divining Top. Otherwise its lists match.

## 10. Files

- `duel_commander_bans.csv`: the ban history loaded by `import_mtgtop8.py load-bans`.
- The downloaded source pages and build/check scripts used during the research were kept
  outside the repository; every row's `source_url` points to its public source.
