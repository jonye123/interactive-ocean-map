"""Copernicus adapter tests, using a small in-memory dataset instead of the real service."""
import numpy as np
import pytest
import xarray as xr

copernicus = pytest.importorskip("copernicus")
import ingest  # noqa: E402
from config import VARIABLES  # noqa: E402


def fake_dataset():
    lat = np.arange(-2.0, 2.0, 0.25)
    lon = np.arange(-160.0, -156.0, 0.25)
    o2 = np.full((2, 1, lat.size, lon.size), 210.0)
    o2[1, 0, :, :2] = np.nan  # a strip of "land"
    return xr.Dataset(
        {"o2": (("time", "depth", "latitude", "longitude"), o2)},
        coords={"time": np.array(["2026-10-16", "2026-11-16"], dtype="datetime64[ns]"),
                "depth": [0.494], "latitude": lat, "longitude": lon},
    )


def test_slice_and_samples(monkeypatch):
    monkeypatch.setattr(copernicus.copernicusmarine, "open_dataset", lambda **kw: fake_dataset())
    cfg = VARIABLES["oxygen"]
    da = copernicus.open_slice(cfg, "last", -180, -70)
    assert da.sizes == {"latitude": 4, "longitude": 4}           # every 4th point
    samples = list(copernicus.samples_from(da))
    assert samples[0][0] == "2026-11-16T00:00:00Z"
    assert all(200 <= s[2] < 204 for s in samples)                # longitudes now 0..360
    assert len(samples) == 12                                     # NaN column dropped
    older = copernicus.open_slice(cfg, "2026-10-10", -180, -70)
    assert str(older["time"].values).startswith("2026-10-16")    # nearest month


def test_ingest_routes_copernicus_variables(monkeypatch):
    called = {}
    monkeypatch.setattr(copernicus, "fetch", lambda cfg, when: called.setdefault("cfg", cfg) and iter(()))
    list(ingest.fetch(VARIABLES["ph"], "last"))
    assert called["cfg"]["var"] == "ph"


def test_missing_login_fails_fast(monkeypatch, tmp_path):
    monkeypatch.delenv("COPERNICUSMARINE_SERVICE_USERNAME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    with pytest.raises(RuntimeError, match="copernicusmarine login"):
        next(copernicus.fetch(VARIABLES["oxygen"]))


def test_elevation_axis_and_extra_length_one_dims(monkeypatch):
    ds = fake_dataset().rename({"depth": "elevation"}).assign_coords(elevation=[-0.494])
    ds = ds.expand_dims(member=[0])  # an extra length-1 dimension must not break reading
    monkeypatch.setattr(copernicus.copernicusmarine, "open_dataset", lambda **kw: ds)
    da = copernicus.open_slice(VARIABLES["ph"] | {"var": "o2"}, "last", -180, -70)
    assert set(da.dims) == {"latitude", "longitude"}
    assert len(list(copernicus.samples_from(da))) == 12
