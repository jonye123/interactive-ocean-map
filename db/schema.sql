-- Database schema for the ocean map (PostgreSQL + PostGIS).
-- Docker runs this once, the first time the database volume is created.
-- Every statement is safe to run again ("if not exists"), and the pipeline does so before it
-- loads regions. That is how an existing database picks up changes made here.

create extension if not exists postgis;

-- The shapes you click on. `scheme` lets several region systems live side by side
-- (today 'grid5' and 'grid1'; later 'h3_r3' or 'longhurst') without changing any other table.
create table if not exists regions (
    region_id  text primary key,
    scheme     text not null,
    name       text not null,
    geom       geometry(MultiPolygon, 4326) not null
);
-- When a region first appeared. Data fetched before then can't include it, so the nightly
-- job fetches those months again. (Added later, hence "alter": it upgrades old databases.)
alter table regions add column if not exists added_at timestamptz not null default now();
-- A spatial index makes "which region contains this point?" fast.
create index if not exists regions_geom_idx on regions using gist (geom);

-- What we measure. Kept in the database so the API can describe itself.
create table if not exists variables (
    key      text primary key,          -- e.g. 'sst'
    label    text not null,
    units    text not null,
    source   text not null,
    dataset  text not null              -- ERDDAP dataset id
);

-- One row per region, per variable, per time step: the heart of the system.
-- The primary key doubles as the main index: "history of sst in region X" is one range scan.
create table if not exists region_stats (
    region_id  text not null references regions (region_id) on delete cascade,
    variable   text not null references variables (key),
    time       timestamptz not null,    -- the data's own timestamp from ERDDAP
    mean       double precision not null,
    min        double precision,
    max        double precision,
    n          integer,                 -- how many samples went into the mean
    primary key (region_id, variable, time)
);
-- Second index for the map view: "all regions for sst at time T".
create index if not exists region_stats_var_time_idx on region_stats (variable, time);

-- A log of every ingest attempt. When numbers look wrong, this is where you start.
create table if not exists ingest_runs (
    id           bigserial primary key,
    variable     text not null,
    requested    text not null,         -- what we asked for, e.g. 'last' or '2026-06-15'
    data_time    timestamptz,           -- what ERDDAP actually returned
    started_at   timestamptz not null default now(),
    finished_at  timestamptz,
    status       text not null default 'running',  -- running | ok | failed
    rows_written integer,
    error        text
);
