"""Unit tests for the pipeline's pure logic (no network, no database)."""
import json
from datetime import date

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


def test_committed_region_file_matches_the_code():
    assert json.loads(regions.OUT.read_text()) == regions.build()


def test_region_names():
    assert regions.describe(-5, 190) == "5°S–0°, 170°W–165°W"
    assert regions.describe(0, 175) == "0°–5°N, 175°E–180°"
    assert regions.describe(0, 355) == "0°–5°N, 5°W–0°"


def test_summarise_groups_and_skips_unknown_regions():
    samples = [
        ("2026-11-16T00:00:00Z", 1.0, 201.0, 10.0),
        ("2026-11-16T00:00:00Z", 2.0, 202.0, 14.0),
        ("2026-11-16T00:00:00Z", 50.0, 10.0, 99.0),   # not one of our regions: ignored
    ]
    stats, t = ingest.summarise(samples, {"g5_0_200"})
    assert t == "2026-11-16T00:00:00Z"
    assert stats == {"g5_0_200": {"mean": 12.0, "min": 10.0, "max": 14.0, "n": 2}}


def test_one_request_asks_for_the_whole_globe():
    url = ingest.griddap_url(VARIABLES["clarity_kd490"], "2026-06-14")
    assert url.endswith("?kd_490[(2026-06-14T00:00:00Z)][(0.0)][0:27:last][0:27:last]")
    assert "[(last)][0:20:last]" in ingest.griddap_url(VARIABLES["sst"])


def test_mid_months_walks_back_across_a_year_boundary():
    assert list(ingest.mid_months(date(2026, 2, 1), 3)) == ["2026-02-14", "2026-01-14", "2025-12-14"]
