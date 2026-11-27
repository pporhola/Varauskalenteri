-- Varauskalenterin tietokanta. Aja kerran Supabasen SQL Editorissa.
-- Vain members-taulun sähköpostiosoitteilla kirjautuneet näkevät ja muokkaavat tietoja.

create table if not exists public.members (
  email text primary key
);

create table if not exists public.units (
  id text primary key,
  name text not null,
  color text not null default '#8fb0c9',
  sort_order int not null default 0
);

create table if not exists public.bookings (
  id text primary key,
  unit text not null references public.units(id) on delete cascade,
  guest text not null default '',
  start_date date not null,
  end_date date not null,
  party text not null default '',
  arrival_time text not null default '',
  note text not null default '',
  unsure boolean not null default false,
  source text,
  booking_uid text,
  updated_at timestamptz not null default now(),
  check (end_date > start_date)
);

create index if not exists bookings_unit_dates on public.bookings (unit, start_date);

-- Onko kirjautunut käyttäjä jäsenlistalla?
create or replace function public.is_member() returns boolean
language sql stable security definer set search_path = public as $$
  select exists (select 1 from public.members m where lower(m.email) = lower(auth.jwt() ->> 'email'));
$$;

alter table public.members  enable row level security;
alter table public.units    enable row level security;
alter table public.bookings enable row level security;

drop policy if exists "members read own" on public.members;
create policy "members read own" on public.members for select to authenticated using (public.is_member());

drop policy if exists "members all units" on public.units;
create policy "members all units" on public.units for all to authenticated
  using (public.is_member()) with check (public.is_member());

drop policy if exists "members all bookings" on public.bookings;
create policy "members all bookings" on public.bookings for all to authenticated
  using (public.is_member()) with check (public.is_member());

revoke all on public.members, public.units, public.bookings from anon;

-- Uusissa projekteissa taulut eivät ole oletuksena rajapinnan käytössä: anna oikeudet erikseen.
-- Rivikohtaiset säännöt yllä rajaavat silti näkyvyyden jäsenille.
grant usage on schema public to authenticated, service_role;
grant select, insert, update, delete on public.units, public.bookings to authenticated, service_role;
grant select on public.members to authenticated, service_role;
grant execute on function public.is_member() to authenticated;

-- Reaaliaikaiset päivitykset sivulle
do $$ begin
  alter publication supabase_realtime add table public.units, public.bookings;
exception when duplicate_object then null; end $$;
