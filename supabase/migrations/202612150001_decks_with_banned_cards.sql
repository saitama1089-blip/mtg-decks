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
