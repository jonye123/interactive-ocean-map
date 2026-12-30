"""Ocean map API (FastAPI + PostGIS).

Run locally:   uvicorn api.main:app --reload       (from the repo root)
Interactive docs at http://localhost:8000/docs once it is running.

Design notes:
- The API only *reads*. All writing happens in the pipeline, so a slow NOAA download can
  never slow down a user's click.
- Every endpoint answers from indexed queries, so responses stay fast as history grows.
- There are two grids. The 5° squares are few, so the browser gets all of them at once. The 1°
  squares are many, so they are served as map tiles: only what is on screen.
- Responses carry Cache-Control headers: stats can change during an ingest (5 minutes), and
  the variable list must always be fresh (no-cache). Regions are big but rarely change, so the
  browser keeps its copy and asks "still the same?" each time (an ETag).
- Answers that everybody asks for are kept in memory until the next ingest (see `cached_query`).
- Responses are compressed. The regions shrink to a small fraction of their size.
"""
import hashlib
import json
import os
from contextlib import asynccontextmanager
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://ocean:ocean@localhost:5432/ocean")
WEB_DIR = Path(os.environ.get("WEB_DIR", Path(__file__).resolve().parent.parent / "web"))

# A pool keeps a few database connections open and lends them to requests, instead of
# paying the cost of a new connection (TCP + auth) on every click.
pool = ConnectionPool(DATABASE_URL, min_size=1, max_size=10, open=False,
                      kwargs={"row_factory": dict_row})


@asynccontextmanager
async def lifespan(_app):
    pool.open()
    yield
    pool.close()


app = FastAPI(title="Ocean map API", version="0.1.0", lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=1000)


COARSE, FINE = "grid5", "grid1"   # region schemes, named in pipeline/regions.py


def query(sql, params=()):
    with pool.connection() as conn:
        return conn.execute(sql, params).fetchall()


def data_version():
    """Changes whenever an ingest has finished. The ingest log already tells us, and it is tiny."""
    row = query("select count(*) as runs, max(finished_at) as newest from ingest_runs where status = 'ok'")[0]
    return row["runs"], row["newest"]


@lru_cache(maxsize=1000)   # "least recently used": when it is full, the answer unused for longest goes
def _remember(_version, sql, params):
    return query(sql, dict(params))


def cached_query(sql, **params):
    """Like query(), but the same question is only worked out once per data version.

    Deciding when to throw a cached answer away is the hard part of caching. Here the version is
    part of the question: after an ingest the version is new, so old answers are never found again
    and fade out by themselves. Nothing has to be cleared, and nobody sees outdated numbers.

    The results are shared between requests, so callers must not change them.
    """
    return _remember(data_version(), sql, tuple(params.items()))


def iso(t):
    return t.isoformat().replace("+00:00", "Z") if t else None


def cache(response, seconds):
    response.headers["Cache-Control"] = f"public, max-age={seconds}"


@app.get("/api/health")
def health():
    query("select 1")
    return {"ok": True}


# Refreshes run daily, so two days without a success means at least one full miss.
STALE_AFTER_HOURS = 48


@app.get("/api/status")
def status(response: Response):
    """When was each variable last refreshed, and is any of them overdue?

    This checks for the *absence of success*, not the presence of errors: a job that never
    started leaves no error behind, but it does leave an old timestamp.
    """
    rows = query("""
        select v.key, max(r.finished_at) as last_success,
               coalesce(max(r.finished_at) < now() - make_interval(hours => %s), true) as stale
        from variables v left join ingest_runs r
          on r.variable = v.key and r.requested = 'last' and r.status = 'ok'
        group by v.key order by v.key
    """, (STALE_AFTER_HOURS,))
    response.headers["Cache-Control"] = "no-store"   # a cached "all fine" would defeat the point
    return {"ok": bool(rows) and not any(r["stale"] for r in rows),
            "variables": {r["key"]: {"last_success": iso(r["last_success"]), "stale": r["stale"]} for r in rows}}


@app.get("/api/variables")
def variables(response: Response):
    """Every variable, with the time steps that have data (newest first)."""
    rows = cached_query("""
        select v.key, v.label, v.units, v.source, v.dataset, array(
          with recursive step(time) as (
            select max(time) from region_stats where variable = v.key
            union all
            select (select max(s.time) from region_stats s where s.variable = v.key and s.time < step.time)
            from step where step.time is not null
          ) select time from step where time is not null) as times
        from variables v order by v.key
    """)
    # "Which times exist?" is about 13 answers hidden in half a million rows per variable. A plain
    # "distinct" reads every row. This hops through the index instead: newest time, then the
    # newest before that, and so on (a "loose index scan").
    # This list changes while an ingest is running, so browsers must re-check it every time.
    # (A 5-minute cache here could hide layers that were loaded a minute ago.)
    response.headers["Cache-Control"] = "no-cache"
    return [{**{k: r[k] for k in ("key", "label", "units", "source", "dataset")},
             "times": [iso(t) for t in sorted(r["times"], reverse=True)]} for r in rows]


@app.get("/api/regions")
def regions(request: Request):
    """All 5° regions as one GeoJSON FeatureCollection, built inside PostGIS."""
    rows = cached_query("""
        select json_build_object(
          'type', 'FeatureCollection',
          'features', json_agg(json_build_object(
             'type', 'Feature',
             'id', rn,
             'properties', json_build_object('region_id', region_id, 'name', name, 'scheme', scheme),
             'geometry', ST_AsGeoJSON(geom, 4)::json) order by region_id)) as fc
        from (select *, row_number() over (order by region_id) - 1 as rn from regions where scheme = %(scheme)s) r
    """, scheme=COARSE)
    body = json.dumps(rows[0]["fc"], separators=(",", ":")).encode()
    # The tag is a fingerprint of the content. If the browser's copy has the same one, answer
    # "304 Not Modified" with no body. A fixed lifetime would show an outdated grid until it ran out.
    # "W/" (weak) because compression changes the bytes but not the meaning.
    etag = f'W/"{hashlib.sha256(body).hexdigest()[:16]}"'
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="application/json", headers=headers)


@app.get("/api/regions/at")
def region_at(lon: float = Query(..., description="Longitude, -180..360"),
              lat: float = Query(..., ge=-90, le=90),
              scheme: str = Query(COARSE, description="Which grid: grid5 or grid1")):
    """Which region contains this point? A spatial query using the GiST index."""
    lon360 = lon % 360  # regions are stored in 0..360 longitudes
    rows = query("""
        select region_id, name from regions
        where scheme = %s and ST_Intersects(geom, ST_SetSRID(ST_Point(%s, %s), 4326)) limit 1
    """, (scheme, lon360, lat))
    if not rows:
        raise HTTPException(404, "No ocean region at that point")
    return rows[0]


@app.get("/api/map/{variable}")
def map_values(variable: str, response: Response,
               at: str | None = Query(None, description="ISO time; newest data on or before it. Default: newest")):
    """One number per 5° region, for colouring the map.

    `tile_time` is the time to ask /api/tiles for: the newest 1° data in the same month. It is
    null if that month has only been loaded at 5°, and then the map keeps the big squares.
    """
    t = query("""
        select max(time) as t from region_stats
        where variable = %s and (%s::timestamptz is null or time <= %s::timestamptz)
    """, (variable, at, at))[0]["t"]
    if t is None:
        raise HTTPException(404, f"No data for {variable!r}" + (f" on or before {at}" if at else ""))
    rows = cached_query("""
        select region_id, s.mean from regions r join region_stats s using (region_id)
        where r.scheme = %(scheme)s and s.variable = %(variable)s and s.time = %(time)s
    """, scheme=COARSE, variable=variable, time=t)
    fine = cached_query("""
        select s.time from region_stats s join regions r using (region_id)
        where r.scheme = %(scheme)s and s.variable = %(variable)s
          and s.time >= date_trunc('month', %(time)s::timestamptz, 'UTC')
          and s.time < date_trunc('month', %(time)s::timestamptz, 'UTC') + interval '1 month'
        order by s.time desc limit 1
    """, scheme=FINE, variable=variable, time=t)
    cache(response, 300)
    return {"variable": variable, "time": iso(t), "tile_time": iso(fine[0]["time"]) if fine else None, "values": {r["region_id"]: r["mean"] for r in rows}}


@app.get("/api/tiles/{variable}/{z}/{x}/{y}.mvt")
def tile(variable: str, z: int, x: int, y: int,
         time: datetime = Query(..., description="Exact time step, from tile_time in /api/map")):
    """The 1° squares inside one map tile, with their values, as a Mapbox Vector Tile.

    A tile address is zoom/column/row: zoom 3 cuts the world into 8 x 8 tiles. PostGIS finds the
    squares that touch the tile (GiST index), looks up each one's value (primary key), and
    encodes the result in a compact binary format the map library draws directly.
    """
    # Below zoom 2 a tile would hold most of the world, which is what tiles are meant to avoid.
    if not 2 <= z <= 8 or not (0 <= x < 2 ** z and 0 <= y < 2 ** z):
        raise HTTPException(404, "No such tile")
    # Regions use longitudes 0..360, tiles -180..180: shift the western half by a full turn.
    # The tile's box is shrunk by a hair (ST_Expand) so that squares merely touching its edge are
    # left out. At 180° such a neighbour would wrap around and be drawn across the whole tile.
    shift = 360 if x < 2 ** (z - 1) else 0
    rows = cached_query("""
        with bounds as (select ST_TileEnvelope(%(z)s, %(x)s, %(y)s) as merc),
        squares as (
          select ST_AsMVTGeom(ST_Transform(ST_Translate(r.geom, -%(shift)s, 0), 3857), merc) as geom,
                 jsonb_strip_nulls(jsonb_build_object('region_id', r.region_id, %(variable)s::text, s.mean)) as props
          from bounds join regions r
            on r.scheme = %(fine)s and r.geom && ST_Expand(ST_Translate(ST_Transform(merc, 4326), %(shift)s, 0), -0.0001)
          left join region_stats s
            on s.region_id = r.region_id and s.variable = %(variable)s and s.time = %(time)s
        )
        select ST_AsMVT(squares, 'squares') as mvt from squares where geom is not null
    """, z=z, x=x, y=y, shift=shift, variable=variable, time=time, fine=FINE)
    return Response(bytes(rows[0]["mvt"]), media_type="application/vnd.mapbox-vector-tile",
                    headers={"Cache-Control": "public, max-age=300"})


@app.get("/api/regions/{region_id}")
def region_detail(region_id: str, response: Response,
                  at: str | None = Query(None, description="ISO time; newest data on or before it")):
    """A region's name and its newest value for every variable (on or before `at`)."""
    head = query("select region_id, name, scheme from regions where region_id = %s", (region_id,))
    if not head:
        raise HTTPException(404, "Unknown region")
    rows = query("""
        select distinct on (variable) variable, time, mean, min, max, n
        from region_stats
        where region_id = %s and (%s::timestamptz is null or time <= %s::timestamptz)
        order by variable, time desc
    """, (region_id, at, at))
    cache(response, 300)
    return {**head[0], "values": {r["variable"]: {"time": iso(r["time"]), "mean": r["mean"], "min": r["min"],
                                                  "max": r["max"], "n": r["n"]} for r in rows}}


@app.get("/api/regions/{region_id}/history")
def region_history(region_id: str, variable: str, response: Response,
                   start: datetime | None = Query(None, alias="from"),
                   end: datetime | None = Query(None, alias="to")):
    """Every time step for one region and variable, oldest first."""
    rows = query("""
        select time, mean, min, max, n from region_stats
        where region_id = %s and variable = %s
          and (%s::timestamptz is null or time >= %s::timestamptz)
          and (%s::timestamptz is null or time <= %s::timestamptz)
        order by time
    """, (region_id, variable, start, start, end, end))
    cache(response, 300)
    return [{**r, "time": iso(r["time"])} for r in rows]


# Serve the map page itself from the same server, so one URL runs everything.
# Mounted last: the /api routes above take priority.
if WEB_DIR.is_dir():
    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
