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
