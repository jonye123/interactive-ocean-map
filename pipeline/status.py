"""Show what is in the database and what went wrong recently.

Run:  python pipeline/status.py

First thing to run when a layer is missing or empty on the map.
"""
import db


def main():
    with db.connect() as conn:
        rows = conn.execute("""
            select v.key, coalesce(sum(s.n), 0) as rows, count(s.time) as times, max(s.time) as newest,
                   (select max(finished_at) from ingest_runs r
                     where r.variable = v.key and requested = 'last' and status = 'ok') as refreshed
            from variables v left join (select variable, time, count(*) as n from region_stats group by 1, 2) s
              on s.variable = v.key
            group by v.key order by v.key
        """).fetchall()
        print(f"{'variable':<15}{'rows':>9}{'times':>8}  {'last refresh':<18}newest")
        for key, n, months, newest, refreshed in rows:
            print(f"{key:<15}{n:>9}{months:>8}  {f'{refreshed:%Y-%m-%d %H:%M}' if refreshed else 'never':<18}{newest or '-- no data: this layer will be greyed out'}")

        fails = conn.execute("""
            select variable, requested, started_at, error from ingest_runs
            where status <> 'ok' order by id desc limit 10
        """).fetchall()
        if fails:
            print("\nRecent failed or unfinished ingest steps (newest first):")
            for var, req, started, err in fails:
                print(f"  {started:%Y-%m-%d %H:%M}  {var} @ {req}: {err or 'still running, or the run was interrupted'}")
        else:
            print("\nNo failed ingest steps logged.")


if __name__ == "__main__":
    main()
