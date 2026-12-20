-- Dedicated Duel Commander project: two tables.
BEGIN;

-- 202611200001_simple_decks_and_cards.sql
-- Simple Duel Commander schema: `decks` (one row per published list), `cards` (one row per
-- card), and `bans` (one row per ban period). Replaces the earlier mtg_decks/cards schema
-- (backed up 2026-11-20). Safe to re-run.

-- One-time removal of the earlier schema; later runs find nothing to drop.
do $$
begin
  if exists (select from information_schema.columns
             where table_schema='public' and table_name='cards' and column_name='oracle_id') then
    drop table public.cards cascade;
  end if;
end $$;
drop table if exists public.mtg_decks cascade;
drop function if exists public.add_reviewed_alias(text,uuid,text),
  public.commander_cohort(uuid[],text,date,date,text,text,integer,integer),
  public.get_commander_card_usage(uuid[],text,date,date,text,text,integer,integer,boolean,boolean,
    integer,integer),
  public.get_commander_decks(uuid[],text,date,date,text,text,integer,integer,uuid,integer,integer),
  public.list_card_names(), public.normalize_card_name(text), public.prepare_mtg_deck(),
  public.resolve_card_name(text), public.set_deck_state(bigint,text,text),
  public.upsert_mtg_deck(jsonb), public.upsert_mtg_decks(jsonb);
-- The earlier upsert_cards returned an integer; drop it once so it can be recreated. Later
-- runs leave the current function in place (a running import may be calling it).
do $$
begin
  if exists (select from pg_proc where oid = to_regprocedure('public.upsert_cards(jsonb)')
             and prorettype = 'integer'::regtype) then
    drop function public.upsert_cards(jsonb);
  end if;
end $$;

do $$
begin
  if to_regclass('public.cards') is not null and obj_description(to_regclass('public.cards'))
     is distinct from 'mtg-decks:duel-commander:simple-v2' then
    raise exception 'public.cards exists but is not this project''s table; review before migrating';
  end if;
  if to_regclass('public.decks') is not null and obj_description(to_regclass('public.decks'))
     is distinct from 'mtg-decks:duel-commander:simple-v2' then
    raise exception 'public.decks exists but is not this project''s table; review before migrating';
  end if;
  if to_regclass('public.bans') is not null and obj_description(to_regclass('public.bans'))
     is distinct from 'mtg-decks:duel-commander:simple-v2' then
    raise exception 'public.bans exists but is not this project''s table; review before migrating';
  end if;
end $$;

-- `name` is the front face ("Emeritus of Woe"); `back_name` the other face ("Demonic Tutor").
create table if not exists public.cards (
  name text primary key check (btrim(name) <> ''),
  back_name text check (back_name is null or btrim(back_name) <> ''),
  scryfall_url text,
  created_at timestamptz not null default now(),
  last_updated timestamptz not null default now()
);
comment on table public.cards is 'mtg-decks:duel-commander:simple-v2';

-- `cards` is the main deck as [{"name", "qty"}], sorted by name; commanders and the companion
-- have their own columns. Names are card front names. Decks are saved before their cards
-- (see missing_cards), so these names are not foreign keys.
create table if not exists public.decks (
  id uuid primary key default gen_random_uuid(),
  source text not null default 'mtgtop8' check (source = 'mtgtop8'),
  source_deck_id bigint not null unique check (source_deck_id > 0),
  main_commander text not null,
  secondary_commander text,
  companion text,
  pilot text,
  cards jsonb not null check (jsonb_typeof(cards) = 'array'),
  format text not null default 'duel_commander' check (format = 'duel_commander'),
  source_url text not null check (source_url like 'https://mtgtop8.com/%'),
  event_name text not null check (btrim(event_name) <> ''),
  event_date date not null,
  player_count integer check (player_count > 0),
  placement text,
  platform text not null default 'unknown'
    check (platform in ('paper','mtgo','other_online','unknown')),
  event_kind text not null default 'unknown' check (event_kind in ('tournament','league','unknown')),
  created_at timestamptz not null default now(),
  last_updated timestamptz not null default now(),
  check (secondary_commander is distinct from main_commander)
);
comment on table public.decks is 'mtg-decks:duel-commander:simple-v2';
-- The first deployed version referenced cards(name); decks now come first.
alter table public.decks drop constraint if exists decks_main_commander_fkey,
  drop constraint if exists decks_secondary_commander_fkey,
  drop constraint if exists decks_companion_fkey;
create index if not exists decks_event_date on public.decks (event_date);
create index if not exists decks_main_commander on public.decks (main_commander);
-- missing_cards(p_updated_since): the decks an import has just saved or changed.
create index if not exists decks_last_updated on public.decks (last_updated);
drop function if exists public.list_cards();

-- One row per ban period. A card banned, unbanned, and banned again has two rows; moving
-- between ban types ends one period and starts another. `banned`: not allowed at all;
-- `banned_as_commander`: allowed in the 99; `banned_as_companion`: allowed except as companion.
-- A card is banned on date D when banned_on <= D and (unbanned_on is null or D < unbanned_on).
-- Bans that began before tracking started (2024) use 2024-01-01 and say so in `notes`.
create table if not exists public.bans (
  id uuid primary key default gen_random_uuid(),
  format text not null default 'duel_commander' check (format = 'duel_commander'),
  card_name text not null check (btrim(card_name) <> ''),
  ban_type text not null
    check (ban_type in ('banned','banned_as_commander','banned_as_companion')),
  banned_on date not null,
  unbanned_on date check (unbanned_on > banned_on),
  source_url text,
  unban_source_url text,
  notes text,
  created_at timestamptz not null default now(),
  last_updated timestamptz not null default now(),
  unique (format, card_name, ban_type, banned_on)
);
comment on table public.bans is 'mtg-decks:duel-commander:simple-v2';
create index if not exists bans_card_name on public.bans (card_name);

-- Card names used by decks or bans that are not in public.cards yet: the importer looks these
-- up on Scryfall after saving decks (banned cards often never appear in a deck). With
-- p_updated_since, only decks saved or changed since then are read, through
-- decks_last_updated; without it, every deck, which can pass the API's statement timeout on a
-- cold database (it stopped the 2026-12-15 import). Bans are always read: a few hundred rows.
-- The first version took no argument; drop it once, or a call without one would be ambiguous.
drop function if exists public.missing_cards();
create or replace function public.missing_cards(p_updated_since timestamptz default null)
returns jsonb
language plpgsql stable set search_path = '' as $$
begin
  -- Two statements, not one with "p_updated_since is null or ...": each keeps its own plan,
  -- so a cached plan for every deck is never reused for the recent ones.
  if p_updated_since is null then
    return (
      select coalesce(jsonb_agg(name order by name), '[]'::jsonb)
      from (
        select x->>'name' as name from public.decks d, jsonb_array_elements(d.cards) x
        union select main_commander from public.decks
        union select secondary_commander from public.decks
        union select companion from public.decks
        union select card_name from public.bans
      ) used
      where name is not null
        and not exists (select 1 from public.cards c where c.name = used.name));
  end if;
  return (
    select coalesce(jsonb_agg(name order by name), '[]'::jsonb)
    from (
      select n.name
      from public.decks d,
           lateral (select x->>'name' as name from jsonb_array_elements(d.cards) x
                    union all select d.main_commander
                    union all select d.secondary_commander
                    union all select d.companion) n
      where d.last_updated >= p_updated_since
      union select card_name from public.bans
    ) used
    where name is not null
      and not exists (select 1 from public.cards c where c.name = used.name));
end $$;

-- Insert a ban period, update it when anything changed (typically a new unbanned_on), or leave
-- it alone. Periods of the same card and ban type may not overlap. Each row is checked on its
-- own: one bad row is reported as an error without stopping the others.
create or replace function public.upsert_bans(p_bans jsonb) returns jsonb
language plpgsql set search_path = '' as $$
declare
  x jsonb; r jsonb; results jsonb := '[]';
  v_name text; v_type text; v_from date; v_to date; v_old public.bans;
  inserted integer := 0; updated integer := 0; unchanged integer := 0; failed integer := 0;
begin
  if jsonb_typeof(p_bans) is distinct from 'array' or jsonb_array_length(p_bans) > 2000 then
    raise exception 'Expected an array of at most 2000 ban periods';
  end if;
  for x in select value from jsonb_array_elements(p_bans) loop
    begin
      v_name := nullif(btrim(x->>'card_name'),'');
      v_type := x->>'ban_type';
      v_from := (x->>'banned_on')::date;
      v_to := nullif(x->>'unbanned_on','')::date;
      if v_name is null or v_from is null then
        raise exception 'card_name and banned_on are required';
      end if;
      perform pg_advisory_xact_lock(hashtextextended('bans:' || v_name, 0));
      if exists (select 1 from public.bans b
                 where b.card_name = v_name and b.ban_type = v_type and b.banned_on <> v_from
                   and daterange(b.banned_on, b.unbanned_on) && daterange(v_from, v_to)) then
        raise exception 'Overlaps another % period for %', v_type, v_name;
      end if;
      select * into v_old from public.bans
        where format = 'duel_commander' and card_name = v_name and ban_type = v_type
          and banned_on = v_from
        for update;
      if not found then
        insert into public.bans (card_name, ban_type, banned_on, unbanned_on, source_url,
          unban_source_url, notes)
        values (v_name, v_type, v_from, v_to, nullif(x->>'source_url',''),
          nullif(x->>'unban_source_url',''), nullif(x->>'notes',''));
        r := jsonb_build_object('action','inserted');
      elsif (v_old.unbanned_on, v_old.source_url, v_old.unban_source_url, v_old.notes)
            is not distinct from (v_to, nullif(x->>'source_url',''),
              nullif(x->>'unban_source_url',''), nullif(x->>'notes','')) then
        r := jsonb_build_object('action','unchanged');
      else
        update public.bans set unbanned_on = v_to, source_url = nullif(x->>'source_url',''),
          unban_source_url = nullif(x->>'unban_source_url',''), notes = nullif(x->>'notes',''),
          last_updated = clock_timestamp()
        where id = v_old.id;
        r := jsonb_build_object('action','updated');
      end if;
    exception when others then
      r := jsonb_build_object('action','error','error',sqlerrm);
    end;
    r := r || jsonb_build_object('card_name', x->>'card_name', 'ban_type', x->>'ban_type',
      'banned_on', x->>'banned_on');
    results := results || jsonb_build_array(r);
    case r->>'action'
      when 'inserted' then inserted := inserted + 1;
      when 'updated' then updated := updated + 1;
      when 'unchanged' then unchanged := unchanged + 1;
      else failed := failed + 1;
    end case;
  end loop;
  return jsonb_build_object('inserted',inserted,'updated',updated,'unchanged',unchanged,
    'failed',failed,'bans',results);
end $$;

-- Every ban in effect on a date, e.g. an event date: [{card_name, ban_type, banned_on, notes}].
create or replace function public.bans_on(p_date date) returns jsonb
language sql stable set search_path = '' as $$
  select coalesce(jsonb_agg(jsonb_build_object('card_name',card_name,'ban_type',ban_type,
    'banned_on',banned_on,'notes',notes) order by ban_type, card_name), '[]'::jsonb)
  from public.bans
  where banned_on <= p_date and (unbanned_on is null or p_date < unbanned_on);
$$;

-- Insert new cards; update one only when its back name or Scryfall page changed.
create or replace function public.upsert_cards(p_cards jsonb) returns jsonb
language plpgsql set search_path = '' as $$
declare
  x jsonb; v_name text; v_back text; v_url text; v_old public.cards;
  inserted integer := 0; updated integer := 0; unchanged integer := 0;
begin
  if jsonb_typeof(p_cards) is distinct from 'array' or jsonb_array_length(p_cards) > 2000 then
    raise exception 'Expected an array of at most 2000 cards';
  end if;
  for x in select value from jsonb_array_elements(p_cards) loop
    v_name := nullif(btrim(x->>'name'),'');
    v_back := nullif(btrim(x->>'back_name'),'');
    v_url := nullif(btrim(x->>'scryfall_url'),'');
    if v_name is null then raise exception 'Each card needs a name'; end if;
    perform pg_advisory_xact_lock(hashtextextended('cards:' || v_name, 0));
    select * into v_old from public.cards where name = v_name for update;
    if not found then
      insert into public.cards (name, back_name, scryfall_url) values (v_name, v_back, v_url);
      inserted := inserted + 1;
    elsif (v_old.back_name, v_old.scryfall_url) is distinct from (v_back, v_url) then
      update public.cards set back_name = v_back, scryfall_url = v_url,
        last_updated = clock_timestamp() where name = v_name;
      updated := updated + 1;
    else
      unchanged := unchanged + 1;
    end if;
  end loop;
  return jsonb_build_object('inserted',inserted,'updated',updated,'unchanged',unchanged);
end $$;

-- Insert a deck, update it if anything changed, or leave it alone. Returns the action taken.
create or replace function public.upsert_deck(p_deck jsonb) returns jsonb
language plpgsql set search_path = '' as $$
declare
  p jsonb := p_deck;
  v_id bigint;
  v_main text := nullif(btrim(p_deck->>'main_commander'),'');
  v_second text := nullif(btrim(p_deck->>'secondary_commander'),'');
  v_companion text := nullif(btrim(p_deck->>'companion'),'');
  v_platform text := coalesce(p_deck->>'platform','unknown');
  v_kind text := coalesce(p_deck->>'event_kind','unknown');
  v_total integer;
  v_new public.decks;
  v_old public.decks;
begin
  if coalesce(p->>'source','mtgtop8') <> 'mtgtop8'
     or coalesce(p->>'format','duel_commander') <> 'duel_commander' then
    raise exception 'Only mtgtop8 Duel Commander decks are accepted';
  end if;
  if jsonb_typeof(p->'source_deck_id') is distinct from 'number' then
    raise exception 'source_deck_id is required';
  end if;
  v_id := (p->>'source_deck_id')::bigint;
  if v_main is null then raise exception 'main_commander is required'; end if;
  if v_second = v_main then raise exception 'The two commanders must be different cards'; end if;
  if jsonb_typeof(p->'cards') is distinct from 'array' or exists (
       select 1 from jsonb_array_elements(p->'cards') x
       where nullif(btrim(x->>'name'),'') is null
          or jsonb_typeof(x->'qty') is distinct from 'number'
          or (x->>'qty')::numeric <= 0 or (x->>'qty')::numeric <> trunc((x->>'qty')::numeric)) then
    raise exception 'cards must be a list of {name, qty} with whole positive quantities';
  end if;
  -- Merge repeated names and sort, so the same list always compares equal.
  select coalesce(jsonb_agg(jsonb_build_object('name',name,'qty',qty) order by name),'[]'::jsonb),
         coalesce(sum(qty),0)
    into v_new.cards, v_total
    from (select btrim(x->>'name') as name, sum((x->>'qty')::integer)::integer as qty
          from jsonb_array_elements(p->'cards') x group by 1) merged;
  v_total := v_total + 1 + (v_second is not null)::integer;
  if v_total <> 100 then
    raise exception 'Expected 100 cards including commanders; got %', v_total;
  end if;
  if exists (select 1 from jsonb_array_elements(v_new.cards) x where x->>'name' in (v_main, v_second))
  then
    raise exception 'A commander cannot also be in the main list';
  end if;

  v_new.main_commander := v_main;
  v_new.secondary_commander := v_second;
  v_new.companion := v_companion;
  v_new.pilot := nullif(btrim(p->>'pilot'),'');
  v_new.source_url := p->>'source_url';
  v_new.event_name := nullif(btrim(p->>'event_name'),'');
  v_new.event_date := (p->>'event_date')::date;
  v_new.player_count := (p->>'player_count')::integer;
  -- MTGO league lists are all 5-0 finishes, so every one counts as first.
  v_new.placement := case when v_platform = 'mtgo' and v_kind = 'league' then '1'
                          else nullif(btrim(p->>'placement'),'') end;
  v_new.platform := v_platform;
  v_new.event_kind := v_kind;

  perform pg_advisory_xact_lock(hashtextextended('decks:' || v_id, 0));
  select * into v_old from public.decks where source_deck_id = v_id for update;
  if not found then
    insert into public.decks (source_deck_id, main_commander, secondary_commander, companion,
      pilot, cards, source_url, event_name, event_date, player_count, placement, platform,
      event_kind)
    values (v_id, v_new.main_commander, v_new.secondary_commander, v_new.companion, v_new.pilot,
      v_new.cards, v_new.source_url, v_new.event_name, v_new.event_date, v_new.player_count,
      v_new.placement, v_new.platform, v_new.event_kind);
    return jsonb_build_object('source_deck_id', v_id, 'action', 'inserted');
  end if;
  if (v_old.main_commander, v_old.secondary_commander, v_old.companion, v_old.pilot, v_old.cards,
      v_old.source_url, v_old.event_name, v_old.event_date, v_old.player_count, v_old.placement,
      v_old.platform, v_old.event_kind)
     is not distinct from
     (v_new.main_commander, v_new.secondary_commander, v_new.companion, v_new.pilot, v_new.cards,
      v_new.source_url, v_new.event_name, v_new.event_date, v_new.player_count, v_new.placement,
      v_new.platform, v_new.event_kind) then
    return jsonb_build_object('source_deck_id', v_id, 'action', 'unchanged');
  end if;
  update public.decks set main_commander = v_new.main_commander,
    secondary_commander = v_new.secondary_commander, companion = v_new.companion,
    pilot = v_new.pilot, cards = v_new.cards, source_url = v_new.source_url,
    event_name = v_new.event_name, event_date = v_new.event_date,
    player_count = v_new.player_count, placement = v_new.placement, platform = v_new.platform,
    event_kind = v_new.event_kind, last_updated = clock_timestamp()
  where source_deck_id = v_id;
  return jsonb_build_object('source_deck_id', v_id, 'action', 'updated');
end $$;

-- A batch of up to 100 decks in one call. Each deck is checked on its own: one bad deck is
-- reported as an error without stopping the others.
create or replace function public.upsert_decks(p_decks jsonb) returns jsonb
language plpgsql set search_path = '' as $$
declare
  p jsonb; r jsonb; results jsonb := '[]';
  inserted integer := 0; updated integer := 0; unchanged integer := 0; failed integer := 0;
begin
  if jsonb_typeof(p_decks) is distinct from 'array'
     or jsonb_array_length(p_decks) not between 1 and 100 then
    raise exception 'Expected a batch of 1 to 100 decks';
  end if;
  for p in select value from jsonb_array_elements(p_decks) loop
    begin
      r := public.upsert_deck(p);
    exception when others then
      r := jsonb_build_object('source_deck_id', p->'source_deck_id', 'action', 'error',
        'error', sqlerrm);
    end;
    results := results || jsonb_build_array(r);
    case r->>'action'
      when 'inserted' then inserted := inserted + 1;
      when 'updated' then updated := updated + 1;
      when 'unchanged' then unchanged := unchanged + 1;
      else failed := failed + 1;
    end case;
  end loop;
  return jsonb_build_object('inserted',inserted,'updated',updated,'unchanged',unchanged,
    'failed',failed,'decks',results);
end $$;

-- Only the server-side service role may read, write, or call these functions.
alter table public.cards enable row level security;
alter table public.decks enable row level security;
alter table public.bans enable row level security;
revoke all on public.cards, public.decks, public.bans from public;
revoke execute on function public.missing_cards(timestamptz), public.upsert_cards(jsonb),
  public.upsert_deck(jsonb), public.upsert_decks(jsonb), public.upsert_bans(jsonb),
  public.bans_on(date) from public;
do $$
declare r text;
begin
  foreach r in array array['anon','authenticated'] loop
    if exists (select from pg_roles where rolname = r) then
      execute format('revoke all on public.cards, public.decks, public.bans from %I', r);
      execute format('revoke execute on function public.missing_cards(timestamptz),
        public.upsert_cards(jsonb), public.upsert_deck(jsonb), public.upsert_decks(jsonb),
        public.upsert_bans(jsonb), public.bans_on(date) from %I', r);
    end if;
  end loop;
  if exists (select from pg_roles where rolname = 'service_role') then
    grant select, insert, update on public.cards, public.decks, public.bans to service_role;
    grant execute on function public.missing_cards(timestamptz), public.upsert_cards(jsonb),
      public.upsert_deck(jsonb), public.upsert_decks(jsonb), public.upsert_bans(jsonb),
      public.bans_on(date) to service_role;
  end if;
end $$;


-- 202612010001_commander_staples.sql
-- Read API for commander staples: search a commander (or partner pair), then list the cards
-- that most of its decks play. Re-runnable: `migrate` applies every migration on each run.

create schema if not exists extensions;
create extension if not exists unaccent with schema extensions;
create extension if not exists pg_trgm with schema extensions;

-- Name key: lowercase, accents removed, letters and digits only.
-- "Ratonhnhaké:ton" -> "ratonhnhaketon"; "Kraum, Ludevic's Opus" -> "kraumludevicsopus".
-- Declared immutable so indexes can use it. unaccent's dictionary is fixed for an install;
-- if it ever changes, REINDEX the three indexes below.
create or replace function public.name_key(p_name text) returns text
language sql immutable strict parallel safe set search_path = '' as $$
  select regexp_replace(lower(extensions.unaccent('extensions.unaccent'::regdictionary, p_name)),
                        '[^a-z0-9]+', '', 'g')
$$;

-- One key per commander set: "kefkacourtmage", or "kraumludevicsopus|tymnatheweaver" for a
-- pair in either order. "C" collation keeps the order independent of the locale.
create or replace function public.commander_group_key(p_main text, p_secondary text)
returns text
language sql immutable parallel safe set search_path = '' as $$
  select case
    when p_secondary is null or btrim(p_secondary) = '' then public.name_key(p_main)
    else least(public.name_key(p_main) collate "C", public.name_key(p_secondary) collate "C")
         || '|' ||
         greatest(public.name_key(p_main) collate "C", public.name_key(p_secondary) collate "C")
  end
$$;

-- The staples functions: exact commander set, then the optional date window. The two name
-- columns ride along so list_commander_sets reads only this index (an index-only scan), not
-- every deck row.
create index if not exists decks_commander_group_covering
  on public.decks (public.commander_group_key(main_commander, secondary_commander), event_date)
  include (main_commander, secondary_commander);
-- The first version, without the names; the index above replaces it.
drop index if exists public.decks_commander_group_date;
-- search_commanders: "contains" search on either commander name.
create index if not exists decks_main_commander_trgm
  on public.decks using gin (public.name_key(main_commander) extensions.gin_trgm_ops);
create index if not exists decks_secondary_commander_trgm
  on public.decks using gin (public.name_key(secondary_commander) extensions.gin_trgm_ops);

-- Commander sets whose commander names contain p_query (case, accents and punctuation
-- ignored), most decks first. Each item: key, commanders (display names from the most recent
-- deck, sorted), decks, first_date, last_date.
create or replace function public.search_commanders(p_query text, p_limit integer default 20)
returns jsonb
language plpgsql stable set search_path = '' as $$
declare q text := public.name_key(p_query);
begin
  if q is null or length(q) < 3 then
    raise exception 'type at least 3 letters or digits';
  end if;
  if p_limit is null or p_limit not between 1 and 50 then
    raise exception 'p_limit must be between 1 and 50';
  end if;
  return coalesce((
    select jsonb_agg(jsonb_build_object('key', s.key, 'commanders', s.commanders,
                                        'decks', s.decks, 'first_date', s.first_date,
                                        'last_date', s.last_date)
                     order by s.decks desc, s.key)
    from (
      select public.commander_group_key(d.main_commander, d.secondary_commander) as key,
             (jsonb_agg(to_jsonb(array(select x from unnest(array[d.main_commander,
                                         d.secondary_commander]) x
                                       where x is not null order by x))
                        order by d.event_date desc))->0 as commanders,
             count(*)::int as decks, min(d.event_date) as first_date,
             max(d.event_date) as last_date
      from public.decks d
      where public.name_key(d.main_commander) like '%' || q || '%'
         or public.name_key(d.secondary_commander) like '%' || q || '%'
      group by 1
      order by count(*) desc, 1
      limit p_limit
    ) s), '[]'::jsonb);
end $$;

-- Cards in at least p_min_share of the decks whose commanders are exactly p_commanders (one
-- name, or a pair in any order; case, accents and punctuation ignored), within
-- [p_since, p_until) when given. Basic lands are left out. Returns key, commanders, decks,
-- first_date, last_date, min_share and cards: [{name, decks, share}], most-played first.
create or replace function public.commander_staples(
  p_commanders text[],
  p_min_share numeric default 0.80,
  p_since date default null,
  p_until date default null)
returns jsonb
language plpgsql stable set search_path = '' as $$
declare k text;
begin
  if p_commanders is null or cardinality(p_commanders) not between 1 and 2
     or exists (select from unnest(p_commanders) c
                where c is null or btrim(c) = '' or length(c) > 200)
     or public.name_key(p_commanders[1]) = public.name_key(p_commanders[2]) then
    raise exception 'p_commanders must hold one commander or two different ones';
  end if;
  if p_min_share is null or p_min_share <= 0 or p_min_share > 1 then
    raise exception 'p_min_share must be greater than 0 and at most 1';
  end if;
  if p_since is not null and p_until is not null and p_until <= p_since then
    raise exception 'p_until must be after p_since';
  end if;
  k := public.commander_group_key(p_commanders[1], p_commanders[2]);
  return (
    with matched as (
      select d.main_commander, d.secondary_commander, d.event_date, d.cards
      from public.decks d
      where public.commander_group_key(d.main_commander, d.secondary_commander) = k
        and (p_since is null or d.event_date >= p_since)
        and (p_until is null or d.event_date < p_until)
    ),
    total as (select count(*)::int as n from matched),
    counted as (
      select x->>'name' as name, count(*)::int as decks
      from matched, jsonb_array_elements(matched.cards) x
      where x->>'name' !~* '^(snow-covered )?(plains|island|swamp|mountain|forest|wastes)$'
      group by 1
    )
    select jsonb_build_object(
      'key', k,
      'commanders', (select to_jsonb(array(select x from unnest(array[m.main_commander,
                                                  m.secondary_commander]) x
                                           where x is not null order by x))
                     from matched m order by m.event_date desc limit 1),
      'decks', (select n from total),
      'first_date', (select min(event_date) from matched),
      'last_date', (select max(event_date) from matched),
      'min_share', p_min_share,
      'cards', coalesce((
        select jsonb_agg(jsonb_build_object('name', c.name, 'decks', c.decks,
                                            'share', round(c.decks::numeric / t.n, 3))
                         order by c.decks desc, c.name)
        from counted c, total t
        where c.decks >= p_min_share * t.n), '[]'::jsonb))
  );
end $$;

-- Same rule as every other function here: only the server-side service role may execute.
-- New functions are executable by PUBLIC by default, so revoke that explicitly.
revoke execute on function public.name_key(text), public.commander_group_key(text, text),
  public.search_commanders(text, integer),
  public.commander_staples(text[], numeric, date, date) from public;
do $$
declare r text;
begin
  foreach r in array array['anon','authenticated'] loop
    if exists (select from pg_roles where rolname = r) then
      execute format('revoke execute on function public.name_key(text),
        public.commander_group_key(text, text), public.search_commanders(text, integer),
        public.commander_staples(text[], numeric, date, date) from %I', r);
    end if;
  end loop;
  if exists (select from pg_roles where rolname = 'service_role') then
    -- Supabase already grants this. The importer's upserts run as service_role and evaluate
    -- the index expressions above, which call extensions.unaccent through name_key.
    grant usage on schema extensions to service_role;
    grant execute on function public.name_key(text), public.commander_group_key(text, text),
      public.search_commanders(text, integer),
      public.commander_staples(text[], numeric, date, date) to service_role;
  end if;
end $$;

-- Ask PostgREST to pick up the new RPCs (delivered when the migration commits).
notify pgrst, 'reload schema';


-- 202612010002_commander_sets.sql
-- Read API for color-identity staples. The database has no color data: a client lists every
-- commander set, resolves the commanders' color identities itself (BrawlAudit uses Scryfall),
-- and asks for the staples of all sets of one identity, pooled by deck.
-- Re-runnable: `migrate` applies every migration on each run. Needs 202612010001.

-- Every commander set (one commander, or a partner pair in either order) with its deck count,
-- most decks first. Each item: key (commander_group_key), commanders (display names from the
-- most recent deck, sorted), decks, first_date, last_date. An optional date window
-- [p_since, p_until) counts only the decks dated inside it; sets with none are left out.
-- BrawlAudit ranks commanders per color identity over the last 6 months, 12 months and 2 years.
-- Served by decks_commander_group_covering as an index-only scan: it needs no deck row.
-- The first version took no argument; drop it once, or a call without one would be ambiguous.
drop function if exists public.list_commander_sets();
create or replace function public.list_commander_sets(
  p_since date default null,
  p_until date default null)
returns jsonb
language plpgsql stable set search_path = '' as $$
begin
  if p_since is not null and p_until is not null and p_until <= p_since then
    raise exception 'p_until must be after p_since';
  end if;
  return (
    select coalesce(jsonb_agg(jsonb_build_object('key', s.key, 'commanders', s.commanders,
                                                 'decks', s.decks, 'first_date', s.first_date,
                                                 'last_date', s.last_date)
                              order by s.decks desc, s.key), '[]'::jsonb)
    from (
      select public.commander_group_key(d.main_commander, d.secondary_commander) as key,
             (jsonb_agg(to_jsonb(array(select x from unnest(array[d.main_commander,
                                         d.secondary_commander]) x
                                       where x is not null order by x))
                        order by d.event_date desc))->0 as commanders,
             count(*)::int as decks, min(d.event_date) as first_date,
             max(d.event_date) as last_date
      from public.decks d
      where (p_since is null or d.event_date >= p_since)
        and (p_until is null or d.event_date < p_until)
      group by 1
    ) s
  );
end
$$;

-- Cards in at least p_min_share of all decks of the given commander sets (keys as returned by
-- list_commander_sets), pooled by deck, within [p_since, p_until) when given. Basic lands are
-- left out. Returns decks, first_date, last_date, min_share, sets: [{key, commanders, decks}]
-- (most decks first) and cards: [{name, decks, share}] (most-played first).
create or replace function public.staples_for_sets(
  p_keys text[],
  p_min_share numeric default 0.80,
  p_since date default null,
  p_until date default null)
returns jsonb
language plpgsql stable set search_path = '' as $$
begin
  if p_keys is null or cardinality(p_keys) not between 1 and 200
     or exists (select from unnest(p_keys) k
                where k is null or btrim(k) = '' or length(k) > 500) then
    raise exception 'p_keys must hold 1 to 200 commander set keys';
  end if;
  if p_min_share is null or p_min_share <= 0 or p_min_share > 1 then
    raise exception 'p_min_share must be greater than 0 and at most 1';
  end if;
  if p_since is not null and p_until is not null and p_until <= p_since then
    raise exception 'p_until must be after p_since';
  end if;
  return (
    with matched as (
      select public.commander_group_key(d.main_commander, d.secondary_commander) as key,
             d.main_commander, d.secondary_commander, d.event_date, d.cards
      from public.decks d
      -- Served by decks_commander_group_covering.
      where public.commander_group_key(d.main_commander, d.secondary_commander) = any(p_keys)
        and (p_since is null or d.event_date >= p_since)
        and (p_until is null or d.event_date < p_until)
    ),
    total as (select count(*)::int as n from matched),
    sets as (
      select m.key,
             (jsonb_agg(to_jsonb(array(select x from unnest(array[m.main_commander,
                                         m.secondary_commander]) x
                                       where x is not null order by x))
                        order by m.event_date desc))->0 as commanders,
             count(*)::int as decks
      from matched m
      group by m.key
    ),
    counted as (
      select x->>'name' as name, count(*)::int as decks
      from matched, jsonb_array_elements(matched.cards) x
      where x->>'name' !~* '^(snow-covered )?(plains|island|swamp|mountain|forest|wastes)$'
      group by 1
    )
    select jsonb_build_object(
      'decks', (select n from total),
      'first_date', (select min(event_date) from matched),
      'last_date', (select max(event_date) from matched),
      'min_share', p_min_share,
      'sets', coalesce((select jsonb_agg(jsonb_build_object('key', s.key,
                                                            'commanders', s.commanders,
                                                            'decks', s.decks)
                                         order by s.decks desc, s.key)
                        from sets s), '[]'::jsonb),
      'cards', coalesce((
        select jsonb_agg(jsonb_build_object('name', c.name, 'decks', c.decks,
                                            'share', round(c.decks::numeric / t.n, 3))
                         order by c.decks desc, c.name)
        from counted c, total t
        where c.decks >= p_min_share * t.n), '[]'::jsonb))
  );
end $$;

-- Only the server-side service role may execute; new functions are executable by PUBLIC by
-- default, so revoke that explicitly.
revoke execute on function public.list_commander_sets(date, date),
  public.staples_for_sets(text[], numeric, date, date) from public;
do $$
declare r text;
begin
  foreach r in array array['anon','authenticated'] loop
    if exists (select from pg_roles where rolname = r) then
      execute format('revoke execute on function public.list_commander_sets(date, date),
        public.staples_for_sets(text[], numeric, date, date) from %I', r);
    end if;
  end loop;
  if exists (select from pg_roles where rolname = 'service_role') then
    grant execute on function public.list_commander_sets(date, date),
      public.staples_for_sets(text[], numeric, date, date) to service_role;
  end if;
end $$;

-- Ask PostgREST to pick up the new RPCs (delivered when the migration commits).
notify pgrst, 'reload schema';


-- 202612120001_card_eras.sql
-- Card eras: when each card could be played, so a card's share counts only the decks that could
-- have run it. A card is legal in the 99 on date D when it was first released on or before D
-- and no `banned` period covers D (banned_on <= D < unbanned_on). `banned_as_commander` only
-- decides which commander decks exist, and `banned_as_companion` never limits the 99, so neither
-- changes a card's window. Ban dates are announcement dates.
-- Re-runnable: `migrate` applies every migration on each run. Needs 202612010002.

-- The first non-digital printing's release date on Scryfall: the day the card became legal in
-- Duel Commander. Null until the importer's release-date step has looked it up.
alter table public.cards add column if not exists first_released_on date;
-- card_usage_by_month finds a card's stored spellings by name key.
create index if not exists cards_name_key on public.cards (public.name_key(name));

-- Replaces the version in 202611200001: also stores first_released_on. A row without one keeps
-- the stored date, so callers that don't know it (older importers) never erase it.
create or replace function public.upsert_cards(p_cards jsonb) returns jsonb
language plpgsql set search_path = '' as $$
declare
  x jsonb; v_name text; v_back text; v_url text; v_released date; v_old public.cards;
  inserted integer := 0; updated integer := 0; unchanged integer := 0;
begin
  if jsonb_typeof(p_cards) is distinct from 'array' or jsonb_array_length(p_cards) > 2000 then
    raise exception 'Expected an array of at most 2000 cards';
  end if;
  for x in select value from jsonb_array_elements(p_cards) loop
    v_name := nullif(btrim(x->>'name'),'');
    v_back := nullif(btrim(x->>'back_name'),'');
    v_url := nullif(btrim(x->>'scryfall_url'),'');
    v_released := nullif(btrim(x->>'first_released_on'),'')::date;
    if v_name is null then raise exception 'Each card needs a name'; end if;
    perform pg_advisory_xact_lock(hashtextextended('cards:' || v_name, 0));
    select * into v_old from public.cards where name = v_name for update;
    if not found then
      insert into public.cards (name, back_name, scryfall_url, first_released_on)
        values (v_name, v_back, v_url, v_released);
      inserted := inserted + 1;
    elsif (v_old.back_name, v_old.scryfall_url, v_old.first_released_on)
          is distinct from (v_back, v_url, coalesce(v_released, v_old.first_released_on)) then
      update public.cards set back_name = v_back, scryfall_url = v_url,
        first_released_on = coalesce(v_released, v_old.first_released_on),
        last_updated = clock_timestamp() where name = v_name;
      updated := updated + 1;
    else
      unchanged := unchanged + 1;
    end if;
  end loop;
  return jsonb_build_object('inserted',inserted,'updated',updated,'unchanged',unchanged);
end $$;

-- Stored cards whose first release date has not been looked up yet, alphabetically.
create or replace function public.cards_without_release_date(p_limit integer default 20000)
returns jsonb
language sql stable set search_path = '' as $$
  select coalesce(jsonb_agg(c.name order by c.name), '[]'::jsonb)
  from (select name from public.cards where first_released_on is null
        order by name limit greatest(coalesce(p_limit, 0), 0)) c
$$;

-- Save looked-up release dates: [{name, first_released_on}]. Returns updated / unchanged /
-- missing (names not in `cards`, which are ignored).
create or replace function public.set_release_dates(p_dates jsonb) returns jsonb
language plpgsql set search_path = '' as $$
declare
  x jsonb; v_name text; v_date date; n integer;
  updated integer := 0; unchanged integer := 0; missing integer := 0;
begin
  if jsonb_typeof(p_dates) is distinct from 'array' or jsonb_array_length(p_dates) > 5000 then
    raise exception 'Expected an array of at most 5000 release dates';
  end if;
  for x in select value from jsonb_array_elements(p_dates) loop
    v_name := nullif(btrim(x->>'name'),'');
    v_date := nullif(btrim(x->>'first_released_on'),'')::date;
    if v_name is null or v_date is null then
      raise exception 'Each entry needs a name and a first_released_on date';
    end if;
    update public.cards set first_released_on = v_date, last_updated = clock_timestamp()
      where name = v_name and first_released_on is distinct from v_date;
    get diagnostics n = row_count;
    if n > 0 then
      updated := updated + 1;
    elsif exists (select from public.cards where name = v_name) then
      unchanged := unchanged + 1;
    else
      missing := missing + 1;
    end if;
  end loop;
  return jsonb_build_object('updated',updated,'unchanged',unchanged,'missing',missing);
end $$;

-- The commander-set keys a read function works on: p_commanders (one commander, or a pair in
-- any order) or p_keys (keys from list_commander_sets), never both. Raises on bad input.
create or replace function public.pool_keys(p_commanders text[], p_keys text[])
returns text[]
language plpgsql immutable set search_path = '' as $$
begin
  if (p_commanders is null) = (p_keys is null) then
    raise exception 'pass either p_commanders or p_keys';
  end if;
  if p_commanders is not null then
    if cardinality(p_commanders) not between 1 and 2
       or exists (select from unnest(p_commanders) c
                  where c is null or btrim(c) = '' or length(c) > 200)
       or public.name_key(p_commanders[1]) = public.name_key(p_commanders[2]) then
      raise exception 'p_commanders must hold one commander or two different ones';
    end if;
    return array[public.commander_group_key(p_commanders[1], p_commanders[2])];
  end if;
  if cardinality(p_keys) not between 1 and 200
     or exists (select from unnest(p_keys) k where k is null or btrim(k) = '' or length(k) > 500) then
    raise exception 'p_keys must hold 1 to 200 commander set keys';
  end if;
  return p_keys;
end $$;

-- Staples whose shares respect bans and release dates. Pass p_commanders (one commander set,
-- like commander_staples) or p_keys (several sets pooled by deck, like staples_for_sets);
-- [p_since, p_until) when given. Returns what those two return (key and commanders for one set,
-- sets for keys) and, for each card, name, decks and share over all the pool's decks. A card
-- that was not legal for the pool's whole span also gets:
--   window: {decks, with_card, share}: only the pool's decks dated inside the card's latest
--     legal period that holds any: since its last unban (until now, or until it was banned
--     again), else since its release or before its ban. An earlier period counts only when no
--     later one has a deck of the pool. share is absent when no deck falls inside any period
--     (banned for the whole span).
--   eras: [{kind, since, until, decks, with_card}], one per legal period, oldest first; kind is
--     before_ban, between_bans, since_unban or since_release; an absent since/until is open.
--   bans: [{banned_on, unbanned_on}] (banned in the 99); released_on when after the first deck.
-- A card is a staple when its fair share reaches p_min_share: with_card >= p_min_share × the
-- window's decks when it has a window, else decks >= p_min_share × the pool's decks. Cards are
-- ordered by fair share, then decks, then name. Basic lands are left out.
-- p_cards (at most 500 names, any spelling: decks match on the front face, ignoring case,
-- accents and punctuation) are returned whatever their share, when the pool has decks: a listed
-- card no deck of the pool plays comes back with decks 0 and, like the others, its window, eras,
-- bans and released_on, so a client can tell "0 of the 1 deck since its release" from "0 of all
-- decks".
-- Release dates come from `cards`, so a card no deck has ever played has none.
-- The first version had no p_cards; drop it once, or calls would be ambiguous.
drop function if exists public.staples_with_eras(text[], text[], numeric, date, date);
create or replace function public.staples_with_eras(
  p_commanders text[] default null,
  p_keys text[] default null,
  p_min_share numeric default 0.70,
  p_since date default null,
  p_until date default null,
  p_cards text[] default null)
returns jsonb
language plpgsql stable set search_path = '' as $$
declare
  v_keys text[] := public.pool_keys(p_commanders, p_keys);
begin
  if p_min_share is null or p_min_share <= 0 or p_min_share > 1 then
    raise exception 'p_min_share must be greater than 0 and at most 1';
  end if;
  if p_since is not null and p_until is not null and p_until <= p_since then
    raise exception 'p_until must be after p_since';
  end if;
  if cardinality(p_cards) > 500
     or exists (select from unnest(p_cards) c
                where c is null or btrim(c) = '' or length(c) > 300) then
    raise exception 'p_cards must hold at most 500 card names, none blank';
  end if;
  return (
    with matched as materialized (
      select public.commander_group_key(d.main_commander, d.secondary_commander) as key,
             d.main_commander, d.secondary_commander, d.event_date, d.cards
      from public.decks d
      -- Served by decks_commander_group_covering.
      where public.commander_group_key(d.main_commander, d.secondary_commander) = any(v_keys)
        and (p_since is null or d.event_date >= p_since)
        and (p_until is null or d.event_date < p_until)
    ),
    total as (
      select count(*)::int as n, min(event_date) as first_date, max(event_date) as last_date
      from matched
    ),
    days as materialized (select event_date, count(*)::int as n from matched group by 1),
    played as materialized (
      select m.event_date, x->>'name' as name
      from matched m, jsonb_array_elements(m.cards) x
      where x->>'name' !~* '^(snow-covered )?(plains|island|swamp|mountain|forest|wastes)$'
    ),
    played_counts as (
      select name, count(*)::int as decks, public.name_key(name) as k from played group by 1
    ),
    -- The listed cards by front face, keyed like the decks' names; basic lands left out, and
    -- all of them when the pool has no decks.
    listed as materialized (
      select distinct on (l.k) l.name, l.k
      from (select btrim(split_part(n, '/', 1)) as name,
                   public.name_key(btrim(split_part(n, '/', 1))) as k
            from unnest(coalesce(p_cards, '{}'::text[])) n) l
      where l.k <> '' and (select n from total) > 0
        and l.name !~* '^(snow-covered )?(plains|island|swamp|mountain|forest|wastes)$'
      order by l.k, l.name
    ),
    -- Listed cards no deck of the pool plays, with the spelling `cards` stores, when exact.
    unplayed as materialized (
      select l.name, l.k, (select c.name from public.cards c where c.name = l.name) as stored
      from listed l
      where not exists (select from played_counts p where p.k = l.k)
    ),
    -- Stored spellings that differ from the list's (accents, punctuation): one pass over
    -- `cards`, made only when some unplayed name has no exact match.
    respelled as (
      select c.k, min(c.name) as name
      from (select c.name, public.name_key(c.name) as k from public.cards c
            where exists (select from unplayed u where u.stored is null)) c
      where c.k in (select u.k from unplayed u where u.stored is null)
      group by c.k
    ),
    -- Every played card, and each unplayed listed one with no decks: under its stored spelling
    -- (so its release date is found), else as listed.
    counted as (
      select name, decks, k from played_counts
      union all
      select coalesce(u.stored, r.name, u.name), 0, u.k
      from unplayed u left join respelled r using (k)
    ),
    ban_rows as (
      select c.name, b.banned_on, b.unbanned_on
      from counted c
      join (select public.name_key(card_name) as k, banned_on, unbanned_on
            from public.bans where ban_type = 'banned') b on b.k = c.k
    ),
    released as (
      select c.name, r.first_released_on as released_on
      from counted c join public.cards r on r.name = c.name
      where r.first_released_on > (select first_date from total)
    ),
    affected as (select name from ban_rows union select name from released),
    -- A legal period starts at the release (open when the card predates the pool) or at an
    -- unban after the release, and ends at the next ban. A start inside a ban period is not
    -- legal; that period begins at the unban, which is a start of its own.
    starts as (
      select a.name, r.released_on as since, false as after_unban
      from affected a left join released r using (name)
      union
      select b.name, b.unbanned_on, true
      from ban_rows b left join released r using (name)
      where b.unbanned_on is not null
        and (r.released_on is null or b.unbanned_on > r.released_on)
    ),
    periods as materialized (
      select row_number() over () as id, s.name, s.since, s.after_unban,
             (select min(b.banned_on) from ban_rows b
              where b.name = s.name
                and b.banned_on >= coalesce(s.since, '-infinity'::date)) as until
      from starts s
      where not exists (
        select from ban_rows b
        where b.name = s.name and b.banned_on <= coalesce(s.since, '-infinity'::date)
          and (b.unbanned_on is null or coalesce(s.since, '-infinity'::date) < b.unbanned_on))
    ),
    -- Counted per day once, then joined to the periods by name: a per-period count over
    -- `played` rescans every card entry of the pool for each period (seconds on big pools).
    affected_days as materialized (
      select p.name, p.event_date, count(*)::int as n
      from played p join affected a using (name)
      group by 1, 2
    ),
    period_decks as (
      select p.id, sum(d.n)::int as decks
      from periods p
      join days d on (p.since is null or d.event_date >= p.since)
                 and (p.until is null or d.event_date < p.until)
      group by p.id
    ),
    period_cards as (
      select p.id, sum(ad.n)::int as with_card
      from periods p
      join affected_days ad on ad.name = p.name
                           and (p.since is null or ad.event_date >= p.since)
                           and (p.until is null or ad.event_date < p.until)
      group by p.id
    ),
    eras as (
      select p.name, p.since, p.until,
             case
               when p.after_unban and p.until is not null then 'between_bans'
               when p.after_unban then 'since_unban'
               when p.until is not null then 'before_ban'
               else 'since_release'
             end as kind,
             coalesce(pd.decks, 0) as decks,
             coalesce(pc.with_card, 0) as with_card
      from periods p
      left join period_decks pd using (id)
      left join period_cards pc using (id)
    ),
    -- The latest period with decks of the pool (periods never overlap, so the latest start is
    -- the latest period); when none has a deck, the latest period, with no decks.
    windows as (
      select distinct on (name) name, decks, with_card
      from eras
      order by name, decks > 0 desc, since desc nulls last
    ),
    scored as (
      select c.name, c.decks, a.name is not null as affected,
             coalesce(w.decks, 0) as w_decks, coalesce(w.with_card, 0) as w_with,
             case
               when a.name is null then c.decks::numeric / nullif(t.n, 0)
               when w.decks > 0 then w.with_card::numeric / w.decks
             end as fair
      from counted c
      cross join total t
      left join affected a using (name)
      left join windows w using (name)
      where c.k in (select k from listed)
         or case
              when a.name is null then c.decks >= p_min_share * t.n
              else w.decks > 0 and w.with_card >= p_min_share * w.decks
            end
    ),
    sets as (
      select m.key,
             (jsonb_agg(to_jsonb(array(select x from unnest(array[m.main_commander,
                                         m.secondary_commander]) x
                                       where x is not null order by x))
                        order by m.event_date desc))->0 as commanders,
             count(*)::int as decks
      from matched m
      group by m.key
    )
    select jsonb_build_object(
      'decks', t.n,
      'first_date', t.first_date,
      'last_date', t.last_date,
      'min_share', p_min_share,
      'cards', coalesce((
        select jsonb_agg(
                 jsonb_build_object('name', s.name, 'decks', s.decks,
                                    'share', round(s.decks::numeric / t.n, 3))
                 || case when not s.affected then '{}'::jsonb else jsonb_strip_nulls(
                      jsonb_build_object(
                        'window', jsonb_build_object(
                          'decks', s.w_decks, 'with_card', s.w_with,
                          'share', case when s.w_decks > 0
                                        then round(s.w_with::numeric / s.w_decks, 3) end),
                        'released_on', (select r.released_on from released r
                                        where r.name = s.name),
                        'bans', (select jsonb_agg(jsonb_build_object(
                                          'banned_on', b.banned_on,
                                          'unbanned_on', b.unbanned_on) order by b.banned_on)
                                 from ban_rows b where b.name = s.name),
                        'eras', (select jsonb_agg(jsonb_build_object(
                                          'kind', e.kind, 'since', e.since, 'until', e.until,
                                          'decks', e.decks, 'with_card', e.with_card)
                                        order by e.since nulls first)
                                 from eras e where e.name = s.name)))
                    end
                 order by s.fair desc nulls last, s.decks desc, s.name)
        from scored s), '[]'::jsonb))
      || case when p_commanders is not null then jsonb_build_object(
           'key', v_keys[1],
           'commanders', (select to_jsonb(array(select x from unnest(array[m.main_commander,
                                                    m.secondary_commander]) x
                                                where x is not null order by x))
                          from matched m order by m.event_date desc limit 1))
         else jsonb_build_object(
           'sets', coalesce((select jsonb_agg(jsonb_build_object('key', s.key,
                                                                 'commanders', s.commanders,
                                                                 'decks', s.decks)
                                              order by s.decks desc, s.key)
                             from sets s), '[]'::jsonb))
         end
    from total t
  );
end $$;

-- One card's share of a pool's decks by month, for every month the data covers. Pass the pool
-- as p_commanders or p_keys (see pool_keys) and the card in any spelling ("Fire // Ice",
-- "fire"): decks match on the front face, ignoring case, accents and punctuation. Returns
--   card: the name decks use; released_on; bans: [{banned_on, unbanned_on}] (banned in the 99);
--   months: [{month, imported_decks, decks, with_card}], month = its first day, oldest first.
--     imported_decks counts every deck that month, so 0 means the month was not imported, and
--     decks 0 with imported_decks > 0 means no deck of this pool that month.
create or replace function public.card_usage_by_month(
  p_card text,
  p_commanders text[] default null,
  p_keys text[] default null)
returns jsonb
language plpgsql stable set search_path = '' as $$
declare
  v_keys text[] := public.pool_keys(p_commanders, p_keys);
  v_card text := public.name_key(btrim(split_part(coalesce(p_card, ''), '/', 1)));
  v_names text[];
begin
  if v_card is null or v_card = '' or length(p_card) > 300 then
    raise exception 'p_card must name a card';
  end if;
  -- `cards` stores each card under the spellings decks use, so decks match it exactly (and
  -- fast). A card whose decks were saved before its cards row compares every name instead.
  select array_agg(c.name order by c.name) into v_names
  from public.cards c where public.name_key(c.name) = v_card;
  return (
    with span as (
      select date_trunc('month', min(event_date))::date as first_month,
             date_trunc('month', max(event_date))::date as last_month
      from public.decks
    ),
    months as (
      select generate_series(first_month, last_month, interval '1 month')::date as month
      from span where first_month is not null
    ),
    imported as (
      select date_trunc('month', event_date)::date as month, count(*)::int as n
      from public.decks group by 1
    ),
    pool as (
      select date_trunc('month', d.event_date)::date as month,
             case
               when v_names is not null then exists (
                 select from unnest(v_names) n
                 where d.cards @> jsonb_build_array(jsonb_build_object('name', n)))
               else exists (
                 select from jsonb_array_elements(d.cards) x
                 where public.name_key(x->>'name') = v_card)
             end as has_card
      from public.decks d
      -- Served by decks_commander_group_covering.
      where public.commander_group_key(d.main_commander, d.secondary_commander) = any(v_keys)
    ),
    by_month as (
      select month, count(*)::int as decks, count(*) filter (where has_card)::int as with_card
      from pool group by 1
    )
    select jsonb_build_object(
      'card', coalesce(v_names[1],
                       (select x->>'name'
                        from public.decks d, jsonb_array_elements(d.cards) x
                        where public.commander_group_key(d.main_commander,
                                                         d.secondary_commander) = any(v_keys)
                          and public.name_key(x->>'name') = v_card
                        limit 1),
                       btrim(split_part(p_card, '/', 1))),
      'released_on', (select min(c.first_released_on) from public.cards c
                      where c.name = any(v_names)),
      'bans', coalesce((select jsonb_agg(jsonb_build_object('banned_on', b.banned_on,
                                                            'unbanned_on', b.unbanned_on)
                                         order by b.banned_on)
                        from public.bans b
                        where b.ban_type = 'banned' and public.name_key(b.card_name) = v_card),
                       '[]'::jsonb),
      'months', coalesce((select jsonb_agg(jsonb_build_object(
                                   'month', m.month,
                                   'imported_decks', coalesce(i.n, 0),
                                   'decks', coalesce(b.decks, 0),
                                   'with_card', coalesce(b.with_card, 0)) order by m.month)
                          from months m
                          left join imported i using (month)
                          left join by_month b using (month)), '[]'::jsonb))
  );
end $$;

-- Only the server-side service role may execute; new functions are executable by PUBLIC by
-- default, so revoke that explicitly. upsert_cards keeps the grants 202611200001 gave it.
revoke execute on function public.cards_without_release_date(integer),
  public.set_release_dates(jsonb), public.pool_keys(text[], text[]),
  public.staples_with_eras(text[], text[], numeric, date, date, text[]),
  public.card_usage_by_month(text, text[], text[]) from public;
do $$
declare r text;
begin
  foreach r in array array['anon','authenticated'] loop
    if exists (select from pg_roles where rolname = r) then
      execute format('revoke execute on function public.cards_without_release_date(integer),
        public.set_release_dates(jsonb), public.pool_keys(text[], text[]),
        public.staples_with_eras(text[], text[], numeric, date, date, text[]),
        public.card_usage_by_month(text, text[], text[]) from %I', r);
    end if;
  end loop;
  if exists (select from pg_roles where rolname = 'service_role') then
    grant execute on function public.cards_without_release_date(integer),
      public.set_release_dates(jsonb), public.pool_keys(text[], text[]),
      public.staples_with_eras(text[], text[], numeric, date, date, text[]),
      public.card_usage_by_month(text, text[], text[]) to service_role;
  end if;
end $$;

-- Ask PostgREST to pick up the new RPCs (delivered when the migration commits).
notify pgrst, 'reload schema';


-- 202612150001_decks_with_banned_cards.sql
-- Decks that used a card banned for its slot on their event date, as a read-only function, so
-- the check needs no direct table query. Safe to re-run.

-- Every deck dated in [p_since, p_until) (both optional) that used a card banned for its slot on
-- the event date: `banned` anywhere (main deck, commander or companion), `banned_as_commander` as
-- a commander, `banned_as_companion` as the companion. The answer should be empty; a row points
-- to a bad source list or an event that played other rules. A ban matches every spelling decks
-- use for its card: `cards` keeps those spellings, compared on name_key (case, accents and
-- punctuation ignored), and the ban's own name counts too. Returns
--   [{source_deck_id, event_date, event_name, source_url, slot, card_name, ban_type,
--     banned_on, unbanned_on?, ban_card_name?}]
-- oldest deck first. card_name is the deck's spelling; ban_card_name is set only when the ban
-- names the card differently; unbanned_on is absent for a ban still in effect.
create or replace function public.decks_with_banned_cards(
  p_since date default null,
  p_until date default null)
returns jsonb
language plpgsql stable set search_path = '' as $$
begin
  if p_since is not null and p_until is not null and p_until <= p_since then
    raise exception 'p_until must be after p_since';
  end if;
  return (
    with spellings as materialized (
      select b.card_name, b.ban_type, b.banned_on, b.unbanned_on, s.name as spelling
      from public.bans b
      cross join lateral (
        select b.card_name as name
        union
        -- Served by cards_name_key.
        select c.name from public.cards c
        where public.name_key(c.name) = public.name_key(b.card_name)) s
    ),
    used as (
      -- Main-deck cards matter only for outright bans, so only those names are kept.
      select d.id, x->>'name' as name, 'main' as slot
      from public.decks d, jsonb_array_elements(d.cards) x
      where (p_since is null or d.event_date >= p_since)
        and (p_until is null or d.event_date < p_until)
        and x->>'name' in (select spelling from spellings where ban_type = 'banned')
      union all
      select d.id, z.name, z.slot
      from public.decks d
      cross join lateral (values (d.main_commander, 'commander'),
                                 (d.secondary_commander, 'commander'),
                                 (d.companion, 'companion')) z(name, slot)
      where z.name in (select spelling from spellings)
        and (p_since is null or d.event_date >= p_since)
        and (p_until is null or d.event_date < p_until)
    ),
    hits as (
      select distinct d.source_deck_id, d.event_date, d.event_name, d.source_url, u.slot,
             u.name as card_name, s.card_name as ban_card_name, s.ban_type, s.banned_on,
             s.unbanned_on
      from used u
      join public.decks d on d.id = u.id
      join spellings s on s.spelling = u.name
       and s.banned_on <= d.event_date
       and (s.unbanned_on is null or d.event_date < s.unbanned_on)
       and (s.ban_type = 'banned'
            or (s.ban_type = 'banned_as_commander' and u.slot = 'commander')
            or (s.ban_type = 'banned_as_companion' and u.slot = 'companion'))
    )
    select coalesce(jsonb_agg(jsonb_strip_nulls(jsonb_build_object(
             'source_deck_id', h.source_deck_id,
             'event_date', h.event_date,
             'event_name', h.event_name,
             'source_url', h.source_url,
             'slot', h.slot,
             'card_name', h.card_name,
             'ban_type', h.ban_type,
             'banned_on', h.banned_on,
             'unbanned_on', h.unbanned_on,
             'ban_card_name', nullif(h.ban_card_name, h.card_name)))
           order by h.event_date, h.source_deck_id, h.slot, h.card_name), '[]'::jsonb)
    from hits h
  );
end $$;

-- Only the server-side service role may execute; new functions are executable by PUBLIC by
-- default, so revoke that explicitly.
revoke execute on function public.decks_with_banned_cards(date, date) from public;
do $$
declare r text;
begin
  foreach r in array array['anon','authenticated'] loop
    if exists (select from pg_roles where rolname = r) then
      execute format('revoke execute on function public.decks_with_banned_cards(date, date)
        from %I', r);
    end if;
  end loop;
  if exists (select from pg_roles where rolname = 'service_role') then
    grant execute on function public.decks_with_banned_cards(date, date) to service_role;
  end if;
end $$;

-- Ask PostgREST to pick up the new RPC (delivered when the migration commits).
notify pgrst, 'reload schema';


COMMIT;
