"""Small database helpers shared by the pipeline scripts.

All writes are "upserts" (insert, or update if the row already exists). That makes every
script idempotent: running it twice gives the same result as running it once, so a failed
or repeated nightly run never creates duplicates.
"""
import json
import os
from contextlib import contextmanager
from pathlib import Path

import psycopg

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://ocean:ocean@localhost:5432/ocean")
SCHEMA = Path(__file__).resolve().parent.parent / "db" / "schema.sql"


def connect():
    return psycopg.connect(DATABASE_URL)


def apply_schema(conn):
    """Bring the database up to date with db/schema.sql. Does nothing if it already is."""
    conn.execute(SCHEMA.read_text())


def upsert_regions(conn, feature_collection, scheme):
    rows = [
        (f["properties"]["region_id"], scheme, f["properties"]["name"], json.dumps(f["geometry"]))
        for f in feature_collection["features"]
    ]
    with conn.cursor() as cur:
        cur.executemany(
            """
            insert into regions (region_id, scheme, name, geom)
            values (%s, %s, %s, ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326)))
            on conflict (region_id) do update
              set scheme = excluded.scheme, name = excluded.name, geom = excluded.geom
            """,
            rows,
        )
    return len(rows)


def upsert_variables(conn, variables):
    with conn.cursor() as cur:
        cur.executemany(
            """
            insert into variables (key, label, units, source, dataset)
            values (%s, %s, %s, %s, %s)
            on conflict (key) do update
              set label = excluded.label, units = excluded.units,
                  source = excluded.source, dataset = excluded.dataset
            """,
            [(k, v["label"], v["units"], v["source"], v["dataset"]) for k, v in variables.items()],
        )


def upsert_stats(conn, variable, time, stats):
    """stats: {region_id: {"mean":..., "min":..., "max":..., "n":...}} for one time step."""
    with conn.cursor() as cur:
        cur.executemany(
            """
            insert into region_stats (region_id, variable, time, mean, min, max, n)
            values (%s, %s, %s, %s, %s, %s, %s)
            on conflict (region_id, variable, time) do update
              set mean = excluded.mean, min = excluded.min, max = excluded.max, n = excluded.n
            """,
            [(rid, variable, time, s["mean"], s.get("min"), s.get("max"), s.get("n"))
             for rid, s in stats.items()],
        )
    return len(stats)


@contextmanager
def ingest_run(conn, variable, requested):
    """Record an ingest attempt in ingest_runs, whether it succeeds or fails.

    Usage:
        with ingest_run(conn, "sst", "last") as run:
            ...
            run["data_time"] = t
            run["rows_written"] = n
    """
    with conn.cursor() as cur:
        cur.execute(
            "insert into ingest_runs (variable, requested) values (%s, %s) returning id",
            (variable, requested),
        )
        run_id = cur.fetchone()[0]
    conn.commit()
    run = {"data_time": None, "rows_written": 0}
    try:
        yield run
        conn.commit()
        status, error = "ok", None
    except Exception as e:  # noqa: BLE001 - we log and re-raise
        conn.rollback()
        status, error = "failed", f"{type(e).__name__}: {e}"
        raise
    finally:
        with conn.cursor() as cur:
            cur.execute(
                """update ingest_runs
                   set finished_at = now(), status = %s, error = %s,
                       data_time = %s, rows_written = %s
                   where id = %s""",
                (status, error, run["data_time"], run["rows_written"], run_id),
            )
        conn.commit()
