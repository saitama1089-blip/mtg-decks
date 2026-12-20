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
