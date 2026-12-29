-- Uusien varausten ilmoitus. Aja kerran Supabasen SQL Editorissa (turvallinen ajaa uudelleen).

-- Milloin ja kuka varauksen lisäsi (synkronoinnin lisäämillä tekijä on tyhjä = Booking.com)
alter table public.bookings add column if not exists created_at timestamptz;
alter table public.bookings add column if not exists created_by text;
update public.bookings set created_at = coalesce(updated_at, now() - interval '30 days') where created_at is null;
alter table public.bookings alter column created_at set default now();
alter table public.bookings alter column created_at set not null;
alter table public.bookings alter column created_by set default (auth.jwt() ->> 'email');

-- Milloin kukin käyttäjä viimeksi kuittasi uudet varaukset nähdyiksi
alter table public.members add column if not exists last_seen timestamptz;

drop policy if exists "members update own" on public.members;
create policy "members update own" on public.members for update to authenticated
  using (lower(email) = lower(auth.jwt() ->> 'email'))
  with check (lower(email) = lower(auth.jwt() ->> 'email'));

grant update (last_seen) on public.members to authenticated;
