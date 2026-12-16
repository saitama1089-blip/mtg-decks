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
