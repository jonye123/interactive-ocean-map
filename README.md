# Interactive Ocean Map

An interactive map of the Pacific Ocean. Click a region to see its surface water conditions,
and how they have changed month by month:

| Layer | What it tells you | Source (via NOAA CoastWatch ERDDAP) |
|---|---|---|
| Sea surface temperature | How warm the water is | NOAA Coral Reef Watch, monthly |
| Temperature anomaly | Warmer or cooler than normal for the month (marine heatwaves, El Niño) | NOAA Coral Reef Watch, monthly |
| Chlorophyll-a | How much plankton is growing (a proxy for nutrients and blooms) | NASA Aqua MODIS, monthly |
| Water clarity (Kd490) | How quickly sunlight fades with depth | NOAA S-NPP VIIRS, monthly |
| Sea surface salinity | Fresher (rain, rivers, ice) or saltier (evaporation) | ESA SMOS, 3-day |

| Layer | What it tells you | Source (Copernicus Marine model, free login) |
|---|---|---|
| Dissolved oxygen | How much oxygen marine life has to breathe | global biogeochemistry model, monthly |
| pH | Acidity; lower pH makes shell and reef building harder | same |
| Nitrate, phosphate | Nutrients that limit plankton growth | same |

The second group comes from a computer model, not a satellite: it has no cloud gaps and covers chemistry
satellites can't see, but the values are estimates. The model keeps a rolling two-year window.

**Where we are:** phase 1 of the plan, a PostGIS database and a FastAPI service, keeping history.
See [docs/architecture.md](docs/architecture.md) for how it fits together and why.

## Run it (phase 1: database + API)

You need Docker Desktop and Python 3.10+.

```bash
# 1. Start the database and the API (first run downloads the PostGIS image)
docker compose up -d

# 2. Install the pipeline's libraries on your machine, and log in to Copernicus once
pip install -r pipeline/requirements.txt
copernicusmarine login      # asks for your Copernicus username and password, saves them in ~/.copernicusmarine

# 3. Load the region grid, then data
python pipeline/regions.py --db             # 664 regions into the database
python pipeline/ingest.py --months-back 12  # newest month + 12 months of history from NOAA
#   (no internet / NOAA down? load the committed snapshot instead:
#    python pipeline/load_snapshot.py)

# 4. Open the map and the API docs
open http://localhost:8000           # the map, now with a month picker and history chart
open http://localhost:8000/docs      # every API endpoint, try them in the browser
```

The pipeline talks to the database on `localhost:5432` (user/password `ocean`/`ocean`, local only).
Set `DATABASE_URL` to point it elsewhere.

`ingest.py` is safe to re-run: every write is an upsert, so repeats never duplicate rows.

**A layer is greyed out or missing?** Run `python pipeline/status.py`. It shows how much data each layer
has and the last failed import steps with their errors. Each attempt is also logged in full:

```bash
docker compose exec db psql -U ocean -c "select variable, requested, data_time, status, rows_written, error from ingest_runs order by id desc limit 20"
```

The ERDDAP server is sometimes slow or answers 503. Failed steps are logged and skipped; run the
same command again later and it will fill the gaps.

## Run it without the API (phase 0 mode)

The page still works from plain files, using the snapshot in `web/data/` (newest month only, no history):

```bash
cd web && python3 -m http.server 8000
```

Refresh that snapshot from the database with `python pipeline/export_static.py`.

## Tests

```bash
pip install -r requirements-dev.txt
createdb ocean_test   # or: docker compose exec db createdb -U ocean ocean_test
TEST_DATABASE_URL=postgresql://ocean:ocean@localhost:5432/ocean_test pytest
```

Pure-logic tests always run; API and database tests run when `TEST_DATABASE_URL` is set.
GitHub Actions runs both on every push.

## Layout

```
db/schema.sql          tables: regions, variables, region_stats, ingest_runs
pipeline/
  config.py            what we measure: datasets, variables, the Pacific outline, grid size
  regions.py           builds the region grid; --db loads it
  ingest.py            downloads, summarises per region, upserts into region_stats
  copernicus.py        the Copernicus Marine source (oxygen, pH, nutrients)
  load_snapshot.py     loads web/data/region_stats.json into the database (offline start)
  export_static.py     writes the newest numbers back out to web/data/ for static mode
  db.py                upserts and the ingest_runs log
  status.py            what's loaded per layer, and recent import failures
api/main.py            FastAPI: read-only endpoints under /api, also serves web/
web/                   the map page (MapLibre GL JS); works with the API or static files
tests/                 pytest
docker-compose.yml     PostGIS + API
```

## Assumptions to revisit

- **Regions are 5° squares.** The database has a `scheme` column so H3 hexagons or ocean provinces can sit
  alongside later.
- **Surface only.** No depth profiles yet.
- **Salinity is a 3-day snapshot** near the middle of each month, not a monthly mean.
- **Copernicus values are model estimates** for the top layer (~0.5 m). Oxygen-poor zones sit deeper (200–1000 m);
  a depth option is a natural next step.

Your Copernicus password stays in `~/.copernicusmarine` on your machine and never goes in the repo.
Ingest checks for it first and fails fast with a clear message instead of waiting for a typed password.

Coastlines: Natural Earth (public domain). Chemistry: E.U. Copernicus Marine Service Information. Map rendering: MapLibre GL JS.
