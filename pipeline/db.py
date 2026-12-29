"""Small database helpers shared by the pipeline scripts.

All writes are "upserts" (insert, or update if the row already exists). That makes every
script idempotent: running it twice gives the same result as running it once, so a failed
or repeated nightly run never creates duplicates.
"""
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


def bulk_load(cur, table, columns, rows):
    """Send rows to a temporary table with COPY, Postgres's bulk-loading command.

    Sending 40,000 rows as 40,000 INSERT statements is slow. COPY streams them all at once, and
    a single INSERT ... SELECT then moves them into the real table. The temporary table is
    private to this connection and disappears when the transaction ends.
    """
    names = ", ".join(columns)
    cur.execute(f"create temp table if not exists new_{table} on commit drop as select {names} from {table} limit 0")
    cur.execute(f"truncate new_{table}")
    with cur.copy(f"copy new_{table} ({names}) from stdin") as copy:
        for row in rows:
            copy.write_row(row)


def upsert_regions(conn, feature_collection, scheme):
    def ewkt(ring):
        return "SRID=4326;MULTIPOLYGON(((" + ",".join(f"{x:g} {y:g}" for x, y in ring) + ")))"

    rows = [
        (f["properties"]["region_id"], scheme, f["properties"]["name"], ewkt(f["geometry"]["coordinates"][0]))
        for f in feature_collection["features"]
    ]
    with conn.transaction(), conn.cursor() as cur:
        bulk_load(cur, "regions", ("region_id", "scheme", "name", "geom"), rows)
        # The last line skips rows that wouldn't change. The nightly job runs this every night,
        # and Postgres would otherwise write 40,000 identical new row versions each time.
        cur.execute("""
            insert into regions as r (region_id, scheme, name, geom)
            select region_id, scheme, name, geom from new_regions
            on conflict (region_id) do update
              set scheme = excluded.scheme, name = excluded.name, geom = excluded.geom
              where (r.scheme, r.name, r.geom) is distinct from (excluded.scheme, excluded.name, excluded.geom)
        """)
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
    columns = ("region_id", "variable", "time", "mean", "min", "max", "n")
    with conn.transaction(), conn.cursor() as cur:
        bulk_load(cur, "region_stats", columns,
                  ((rid, variable, time, s["mean"], s.get("min"), s.get("max"), s.get("n"))
                   for rid, s in stats.items()))
        cur.execute(f"""
            insert into region_stats ({", ".join(columns)}) select {", ".join(columns)} from new_region_stats
            on conflict (region_id, variable, time) do update
              set mean = excluded.mean, min = excluded.min, max = excluded.max, n = excluded.n
        """)
    return len(stats)


def drop_older_in_month(conn, variable, time, scheme):
    """Keep one time step per month for this grid: the one just loaded.

    Salinity has a new time step every 3 days. At 1° that would add millions of rows a year
    that the map, which is monthly, never shows.
    """
    conn.execute("""
        delete from region_stats s using regions r
        where r.region_id = s.region_id and r.scheme = %(scheme)s
          and s.variable = %(variable)s and s.time <> %(time)s
          and s.time >= date_trunc('month', %(time)s::timestamptz, 'UTC')
          and s.time < date_trunc('month', %(time)s::timestamptz, 'UTC') + interval '1 month'
    """, {"scheme": scheme, "variable": variable, "time": time})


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
