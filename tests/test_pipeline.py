"""Unit tests for the pipeline's pure logic (no network, no database)."""
import json
from datetime import date

import numpy as np
import requests
import xarray as xr

import ingest
import regions
from config import VARIABLES


def test_cell_of_handles_negative_latitudes():
    assert regions.cell_of(-0.1, 200.2) == (-5, 200)
    assert regions.cell_of(4.99, 359.9) == (0, 355)


def test_grid_covers_every_ocean_and_skips_land():
    fc = regions.build()
    ids = [f["properties"]["region_id"] for f in fc["features"]]
    assert len(ids) == len(set(ids)) > 1500
    assert not any(i.startswith("g5_85_") for i in ids)   # the map can't draw these
    for sea in [(2, 202), (30, 320), (-20, 80), (-65, 200), (83, 10), (36, 18), (22, 38), (15, 285)]:
        assert regions.region_id(*regions.cell_of(*sea)) in ids, sea   # incl. Mediterranean, Red Sea, Caribbean
    for land in [(22, 12), (52, 82), (42, 262), (-88, 100), (42, 52)]:
        assert regions.region_id(*regions.cell_of(*land)) not in ids, land   # incl. Antarctica, Caspian


def test_the_fine_grid_divides_the_coarse_one():
    coarse = {f["properties"]["region_id"] for f in regions.build()["features"]}
    fine = regions.build(1.0)["features"]
    assert len(fine) > 40_000
    south_west = [f["geometry"]["coordinates"][0][0] for f in fine]
    missing = {regions.region_id(*regions.cell_of(lat, lon)) for lon, lat in south_west} - coarse
    assert len(missing) < 20   # slivers of sea that only the finer check notices
    assert fine[0]["properties"]["region_id"].startswith("g1_")


def test_committed_region_file_matches_the_code():
    assert json.loads(regions.OUT.read_text()) == regions.build()


def test_region_names():
    assert regions.describe(-5, 190) == "5°S–0°, 170°W–165°W"
    assert regions.describe(0, 175) == "0°–5°N, 175°E–180°"
    assert regions.describe(0, 355) == "0°–5°N, 5°W–0°"


def test_summarise_groups_and_skips_unknown_regions():
    nan = np.nan
    grid = ("2026-11-16T00:00:00Z", np.array([50.0, 2.5, 1.5]), np.array([10.0, -159.0, -158.0]),   # north first, -180..180
            np.array([[99.0, nan, nan], [nan, 14.0, nan], [nan, 10.0, 12.0]]))
    assert ingest.summarise(grid, {"g5_0_200"}) == {   # 50°N 10°E is not one of our regions: ignored
        "g5_0_200": {"mean": 12.0, "min": 10.0, "max": 14.0, "n": 3}}
    fine = ingest.summarise(grid, {"g1_1_201", "g1_2_201", "g1_1_202"}, 1.0)
    assert {k: v["mean"] for k, v in fine.items()} == {"g1_1_201": 10.0, "g1_2_201": 14.0, "g1_1_202": 12.0}


def test_summarise_at_the_edges_of_the_world():
    grid = ("t", np.array([-90.0, 90.0]), np.array([-180.0, -0.001, 0.0, 359.999]), np.ones((2, 4)))
    ids = {f"g1_{lat}_{lon}" for lat in (-90, 90) for lon in (0, 180, 359)}
    stats = ingest.summarise(grid, ids, 1.0)
    assert stats["g1_-90_359"]["n"] == 2 and stats["g1_-90_180"]["n"] == stats["g1_-90_0"]["n"] == 1


def test_reads_noaas_netcdf_files(monkeypatch):
    """The same layout ERDDAP sends: NetCDF 3, an extra altitude axis, a number standing for "no data"."""
    ds = xr.Dataset({"kd_490": (("time", "altitude", "latitude", "longitude"), np.array([[[[0.1, np.nan], [0.2, 0.3]]]], "f4"))},
                    coords={"time": np.array(["2026-11-01"], "datetime64[ns]"), "altitude": [0.0],
                            "latitude": [1.0, 0.75], "longitude": [200.0, 200.25]})
    encoding = {"kd_490": {"_FillValue": np.float32(-6.5534)}, "time": {"units": "seconds since 1970-01-01T00:00:00Z", "dtype": "f8"}}
    resp = requests.Response()
    resp.status_code, resp._content = 200, bytes(ds.to_netcdf(engine="scipy", encoding=encoding))
    monkeypatch.setattr(ingest.requests, "get", lambda *a, **kw: resp)
    t, lats, lons, values = ingest.fetch(VARIABLES["clarity_kd490"])
    assert t == "2026-11-01T00:00:00Z" and values.shape == (2, 2)
    assert np.isnan(values[0, 1]) and abs(values[1, 1] - 0.3) < 1e-6


def test_one_request_asks_for_the_whole_globe():
    url = ingest.griddap_url(VARIABLES["clarity_kd490"], "2026-06-14")
    assert url.endswith("?kd_490[(2026-06-14T00:00:00Z)][(0.0)][0:7:last][0:7:last]")
    assert "[(last)][0:5:last]" in ingest.griddap_url(VARIABLES["sst"])


def test_mid_months_walks_back_across_a_year_boundary():
    assert list(ingest.mid_months(date(2026, 2, 1), 3)) == ["2026-02-14", "2026-01-14", "2025-12-14"]
