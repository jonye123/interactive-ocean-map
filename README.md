# Interactive Ocean Map

An interactive map of the Pacific Ocean. Click a region to see its surface water conditions:

| Layer | What it tells you | Source (via NOAA CoastWatch ERDDAP) |
|---|---|---|
| Sea surface temperature | How warm the water is | NOAA Coral Reef Watch, monthly |
| Temperature anomaly | Warmer or cooler than normal for the month (marine heatwaves, El Niño) | NOAA Coral Reef Watch, monthly |
| Chlorophyll-a | How much plankton is growing (a proxy for nutrients and blooms) | NASA Aqua MODIS, monthly |
| Water clarity (Kd490) | How quickly sunlight fades with depth | NOAA S-NPP VIIRS, monthly |
| Sea surface salinity | Fresher (rain, rivers, ice) or saltier (evaporation) | ESA SMOS, 3-day |

This is **phase 0** of the plan: a static prototype with no server. Later phases add a database and API,
nightly updates, deeper chemistry (oxygen, pH, nutrients), then reefs and fish.
See [docs/architecture.md](docs/architecture.md) for the design and the reasons behind it.

## Run it

```bash
cd web
python3 -m http.server 8000
# open http://localhost:8000
```

The page needs to be served over HTTP (not opened as a file) because it `fetch()`es its data files.

## Refresh the data

```bash
pip install -r pipeline/requirements.txt
python3 pipeline/regions.py   # rebuild the region grid  -> web/data/regions.geojson
python3 pipeline/ingest.py    # download latest data     -> web/data/region_stats.json
```

`ingest.py` asks ERDDAP for the newest month of each dataset, sampled about every 1°, and averages the samples
inside each region (also keeping min, max and sample count). It takes a few minutes; the ERDDAP server is
sometimes slow or returns 503, in which case run it again.

**About the committed snapshot:** the `region_stats.json` in this first commit was pulled with the same ERDDAP
queries but assembled outside the script, so it holds region means only. The first real `ingest.py` run will add
min/max/count, which the page already knows how to show.

## Layout

```
pipeline/
  config.py     what we measure: datasets, variables, the Pacific outline, grid size
  regions.py    builds the region grid (5° squares inside the Pacific outline)
  ingest.py     downloads the data and summarises it per region
web/
  index.html    the page
  app.js        map, layer switcher, click-to-inspect panel (MapLibre GL JS)
  style.css
  data/         files the page loads (regions, stats, coastlines)
docs/
  architecture.md
```

## Assumptions to revisit

These were picked to get a first draft running; none are locked in.

- **Regions are 5° squares.** Simple and good enough to see patterns. The plan is to move to H3 hexagons
  (equal-area) and offer ocean provinces (Longhurst) as a grouping. Only `regions.py` would change.
- **Surface only, latest month only.** No depth profiles or history yet.
- **"Pacific"** is a hand-drawn outline in `config.py` (120°E to 70°W, 60°S to 60°N).
- **No login-required data yet.** Oxygen, pH and nutrients come from Copernicus Marine, which needs a free account.

Coastlines: Natural Earth (public domain). Map rendering: MapLibre GL JS.
