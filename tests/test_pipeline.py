"""Unit tests for the pipeline's pure logic (no network, no database)."""
from datetime import date

import ingest
import regions
from config import VARIABLES


def test_point_in_polygon():
    square = [(0, 0), (10, 0), (10, 10), (0, 10), (0, 0)]
    assert regions.point_in_polygon(5, 5, square)
    assert not regions.point_in_polygon(15, 5, square)


def test_cell_of_handles_negative_latitudes():
    assert regions.cell_of(-0.1, 200.2) == (-5, 200)
    assert regions.cell_of(4.99, 359.9) == (0, 355)


def test_grid_ids_are_unique_and_inside_the_pacific():
    fc = regions.build()
    ids = [f["properties"]["region_id"] for f in fc["features"]]
    assert len(ids) == len(set(ids)) > 500
    assert "g5_0_200" in ids          # central equatorial Pacific
    assert "g5_20_280" not in ids     # Caribbean side of Central America


def test_region_names():
    assert regions.describe(-5, 190) == "5°S–0°, 170°W–165°W"


def test_summarise_groups_and_skips_unknown_regions():
    samples = [
        ("2026-11-16T00:00:00Z", 1.0, 201.0, 10.0),
        ("2026-11-16T00:00:00Z", 2.0, 202.0, 14.0),
        ("2026-11-16T00:00:00Z", 50.0, 10.0, 99.0),   # not a Pacific region: ignored
    ]
    stats, t = ingest.summarise(samples, {"g5_0_200"})
    assert t == "2026-11-16T00:00:00Z"
    assert stats == {"g5_0_200": {"mean": 12.0, "min": 10.0, "max": 14.0, "n": 2}}


def test_minus_180_datasets_are_requested_in_two_pieces():
    cfg = VARIABLES["chlorophyll"]
    assert not cfg["lon360"]
    urls = [ingest.griddap_url(cfg, a, b, "2026-06-15") for a, b in ingest.lon_ranges(cfg)]
    assert len(urls) == 2
    assert all("[(2026-06-15T00:00:00Z)]" in u for u in urls)


def test_mid_months_walks_back_across_a_year_boundary():
    assert list(ingest.mid_months(date(2026, 2, 1), 3)) == ["2026-02-15", "2026-01-15", "2025-12-15"]
