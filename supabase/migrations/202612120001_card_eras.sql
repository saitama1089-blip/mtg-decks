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
