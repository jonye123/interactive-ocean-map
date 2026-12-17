# Architecture

A learning-oriented walkthrough of how the map works now, and where it is going.

## The core idea: do the heavy work ahead of time

Satellite ocean data comes as huge grids (one value every 4–5 km, every day or month). A browser cannot
download and average millions of values every time someone clicks. So the system is split in two:

```
 [ NOAA ERDDAP ]  --(batch job: download, average per region)-->  [ small summary files ]
                                                                         |
                                                     (page loads once)   v
                                                                  [ browser map ]
                                                           click = look up region_id
```

- **Batch side** (`pipeline/`): slow, runs occasionally, talks to the outside world.
- **Serving side** (`web/`): fast, dumb, only reads precomputed answers.

This "precompute, then serve" split is the most common pattern in data products. Everything later in the plan
keeps it and just makes each half sturdier.

## Regions are just ids

Every region has a stable `region_id` (e.g. `g5_-10_200`: 5° grid, south edge -10°, west edge 200°E).
The stats file is keyed by that id, and the map joins the two at load time.

Because nothing else depends on *how* regions are shaped, we can swap the 5° grid for H3 hexagons or
ecological provinces later by changing only `regions.py`. This is the "decouple storage from presentation"
idea from the design doc.

## The antimeridian problem

The Pacific straddles 180° longitude, where -180 and +180 meet. Most tools assume -180..180, which would cut
the ocean in half. We use 0..360 longitudes for regions (so the Pacific is one continuous range, 120 to 290),
and make coastline outlines continuous too. If you see stripes across the map later, this is the usual
culprit.

## Why each piece

| Piece | Choice now | Why | Likely next |
|---|---|---|---|
| Data access | ERDDAP griddap URLs | No login, one URL = one subset, can sample with a stride | Add Copernicus Marine for O2, pH, nutrients |
| Summary storage | JSON files | Zero setup; fine for ~700 regions × 5 variables | PostGIS table `region_stats(region_id, variable, time, mean, min, max, n)` |
| API | none (static files) | Nothing to deploy | FastAPI: `/regions/{id}/stats?from=&to=` once there is history |
| Map | MapLibre GL JS + GeoJSON | Open source, GPU-drawn, handles thousands of shapes | Vector tiles (PMTiles) when regions get finer |
| Scheduling | run by hand | First draft | Nightly job (cron / GitHub Actions) |

## Phases

0. **Static prototype** (this): one snapshot, five surface variables, 5° grid.
1. Database + API, keep history so you can see change over time.
2. Nightly automation, tiles, caching.
3. Deploy online.
4. Reefs (Allen Coral Atlas, Coral Reef Watch bleaching alerts).
5. Fish (OBIS occurrences, Global Fishing Watch).

## Things worth learning next

- Try changing `CELL_DEG` in `config.py` to 2.5 and re-running the pipeline: 4× the regions. Watch file size
  and map speed. That pressure is what motivates vector tiles and a database.
- Read one ERDDAP URL from `ingest.py` in your browser and change the stride. That is "push the query to the
  data server" in practice.
