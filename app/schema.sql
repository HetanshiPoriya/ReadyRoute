-- ReadyRoute. PostgreSQL is the only record of offers and trips.
create table if not exists settings (k text primary key, v text not null);

create table if not exists hospitals (
  id text primary key, area text not null, lat float not null, lon float not null, node int not null,
  caps text[] not null, icu int not null check (icu >= 0),
  icu_used int not null default 0, check (icu_used >= 0 and icu_used <= icu));

create table if not exists offers (
  hospital_id text references hospitals, type text, count int not null, used int not null default 0,
  expires timestamptz not null, paused boolean not null default false, conditions text not null default '',
  primary key (hospital_id, type), check (used >= 0 and used <= count));

create table if not exists trips (
  id serial primary key, code text not null, track text not null unique, type text not null, severity text, age text,
  vitals text not null default '', place text not null, state text not null default 'new',
  plan int not null default 0, bypass boolean not null default false,
  hospital_id text references hospitals, held boolean not null default false, icu_held boolean not null default false,
  excluded text[] not null default '{}', ranking jsonb not null default '[]', why text not null default '',
  note text not null default '', node int not null,
  route jsonb not null default '[]',           -- [[lat, lon, seconds, node], ...]
  leg_start timestamptz, eta timestamptz, eta_sent timestamptz, near_sent boolean not null default false,
  last_ping timestamptz, offline boolean not null default false,
  created timestamptz not null, closed timestamptz);

create table if not exists requests (key text primary key, trip_id int not null, reply jsonb not null);

-- Alerts are saved in the same transaction as the match, then sent (outbox).
create table if not exists alerts (
  id serial primary key, trip_id int references trips, hospital_id text references hospitals, kind text not null,
  body jsonb not null, created timestamptz not null, sent timestamptz, opened timestamptz,
  called timestamptz, escalated timestamptz, cancelled boolean not null default false);

create table if not exists outcomes (
  id serial primary key, hospital_id text references hospitals, trip_id int references trips, type text not null,
  from_offer boolean not null, kept boolean not null, reason text not null default '', at timestamptz not null);

create table if not exists closures (
  id serial primary key, name text not null, lat float not null, lon float not null, radius float not null);

create table if not exists asks (
  hospital_id text references hospitals, type text, at timestamptz not null, primary key (hospital_id, type));

-- Audit log: who did what, and when.
create table if not exists events (
  id serial primary key, at timestamptz not null, who text not null, msg text not null, trip_id int);
