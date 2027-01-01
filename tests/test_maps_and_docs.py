"""Tests for bundled Morocco 2027 routes, Offline OpenTopoMap MBTiles, tile downloader, and Field Docs API."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from helpers import AuthedTestClient as TestClient

from app.main import create_app
from app.tile_downloader import (
    PNG_MAGIC,
    deg2tile,
    download_tiles_to_mbtiles,
    estimate_tile_plan,
    init_mbtiles,
    mbtiles_stats,
    plan_corridor_tiles,
    write_tile_bytes,
    xyz_to_tms_y,
)
from app.tiles import DEFAULT_ROUTES_DIR, DEFAULT_STARTER_MBTILES, list_track_catalog

EXPECTED_ROUTES = {
    "Morocco_2027_OSM_Hybrid_v3.gpx",
    "Morocco_2027_OSM_Max_Sand.gpx",
    "Morocco_2027_OSM_Master_Expedition.gpx",
    "Morocco_Overland_Chris_Scott_OSM_Appendix.gpx",
    "Dakhla_Challenge_2012.gpx",
}

EXPECTED_DOCS = {"README", "USE_CASE_PRESETS", "JOINING_THE_CONVOY", "ANDROID_ATAK_SETUP", "RADIO_ARCHITECTURE", "DEVICE_SETTINGS", "ATAK_AND_OFFLINE_MAPS"}


def test_morocco_routes_bundled_and_served(tmp_path: Path):
    catalog = list_track_catalog(tracks_dir=tmp_path / "tracks")
    ids = {item["id"] for item in catalog}
    assert EXPECTED_ROUTES.issubset(ids)

    for item in catalog:
        assert (DEFAULT_ROUTES_DIR / item["id"]).exists()
        assert item["tracks"] > 0
        assert item["distance_km"] > 0
        assert item["bbox"] and len(item["bbox"]) == 4

    hybrid = next(x for x in catalog if x["id"] == "Morocco_2027_OSM_Hybrid_v3.gpx")
    assert hybrid["default_visible"] is True

    app = create_app(start_demo=False, data_dir=tmp_path)
    with TestClient(app) as client:
        r = client.get("/api/tracks")
        assert r.status_code == 200
        api_ids = {t["id"] for t in r.json()["tracks"]}
        assert EXPECTED_ROUTES.issubset(api_ids)

        g = client.get("/api/tracks/Morocco_2027_OSM_Hybrid_v3.gpx/geojson")
        assert g.status_code == 200
        geo = g.json()
        assert geo["type"] == "FeatureCollection"
        assert len(geo["features"]) > 50

        bad = client.get("/api/tracks/..%2FREADME.md/geojson")
        assert bad.status_code in (400, 404)


def test_starter_opentopo_mbtiles_valid_and_served(tmp_path: Path):
    assert DEFAULT_STARTER_MBTILES.exists()
    size_mb = DEFAULT_STARTER_MBTILES.stat().st_size / (1024 * 1024)
    assert size_mb < 35.0

    stats = mbtiles_stats(DEFAULT_STARTER_MBTILES)
    assert stats["exists"] is True
    assert stats["total_tiles"] >= 500
    for z in ("5", "6", "7", "8", "9", "10"):
        assert stats["zooms"].get(z, 0) > 0

    conn = sqlite3.connect(f"file:{DEFAULT_STARTER_MBTILES}?mode=ro", uri=True)
    row = conn.execute("SELECT zoom_level, tile_column, tile_row, tile_data FROM tiles WHERE zoom_level=6 LIMIT 1").fetchone()
    conn.close()
    assert row is not None
    z, x, tms_y, data = row
    assert bytes(data).startswith(PNG_MAGIC)
    y_xyz = (1 << int(z)) - 1 - int(tms_y)

    # App copies starter pack into tmp_path/tiles/morocco_opentopo.mbtiles and serves it
    app = create_app(start_demo=False, data_dir=tmp_path)
    with TestClient(app) as client:
        sources = client.get("/api/tiles/sources").json()["sources"]
        assert any(s["id"] == "morocco_opentopo" for s in sources)

        tile_resp = client.get(f"/api/tiles/morocco_opentopo/{z}/{x}/{y_xyz}")
        assert tile_resp.status_code == 200
        assert tile_resp.headers["content-type"].startswith("image/png")
        assert tile_resp.content.startswith(PNG_MAGIC)

        st = client.get("/api/tiles/opentopo/status")
        assert st.status_code == 200
        assert st.json()["pack"]["total_tiles"] == stats["total_tiles"]

        est = client.post(
            "/api/tiles/opentopo/estimate",
            json={"route_ids": ["Morocco_2027_OSM_Hybrid_v3.gpx"], "minzoom": 10, "maxzoom": 11, "pad": 0},
        )
        assert est.status_code == 200
        assert est.json()["total_tiles"] > est.json()["already_cached"]
        assert est.json()["to_download"] > 0


def test_tile_downloader_planner_tms_and_validation(tmp_path: Path):
    # Merzouga should produce valid Web Mercator tiles & symmetric TMS flip
    x, y = deg2tile(31.0994, -4.0127, 8)
    tms_y = xyz_to_tms_y(8, y)
    assert xyz_to_tms_y(8, tms_y) == y

    tiles = plan_corridor_tiles([(31.0994, -4.0127), (29.8450, -6.1650)], 8, 9, pad=0)
    assert len(tiles) >= 2
    assert tiles[0][0] == 8
    padded = plan_corridor_tiles([(31.0994, -4.0127)], 8, 8, pad=1)
    assert len(padded) == 9

    mb = tmp_path / "test.mbtiles"
    init_mbtiles(mb)
    with pytest.raises(ValueError, match="non-PNG"):
        write_tile_bytes(mb, 8, x, y, b"not-a-png")

    fake_png = PNG_MAGIC + b"\x00\x00\x00\rIHDRfake"
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = fake_png
    mock_resp.headers = {}

    with patch("app.tile_downloader.httpx.Client") as mock_client_cls:
        mock_client = MagicMock()
        mock_client.get.return_value = mock_resp
        mock_client_cls.return_value.__enter__.return_value = mock_client

        res1 = download_tiles_to_mbtiles(mb, [(8, x, y)], delay_secs=0)
        assert res1["done"] == 1
        assert res1["skipped"] == 0
        assert res1["failed"] == 0

        # Second run skips cached tile
        res2 = download_tiles_to_mbtiles(mb, [(8, x, y)], delay_secs=0)
        assert res2["done"] == 0
        assert res2["skipped"] == 1

    est = estimate_tile_plan([(8, x, y), (8, x + 1, y)], mbtiles_path=mb)
    assert est["already_cached"] == 1
    assert est["to_download"] == 1


def test_field_docs_api_and_traversal_guard(tmp_path: Path):
    app = create_app(start_demo=False, data_dir=tmp_path)
    with TestClient(app) as client:
        r = client.get("/api/docs")
        assert r.status_code == 200
        slugs = {d["slug"] for d in r.json()["docs"]}
        assert EXPECTED_DOCS == slugs

        for slug in EXPECTED_DOCS:
            d = client.get(f"/api/docs/{slug}")
            assert d.status_code == 200
            assert len(d.json()["markdown"]) > 200

        bad = client.get("/api/docs/..%2FREADME")
        assert bad.status_code in (400, 404)

        missing = client.get("/api/docs/DOES_NOT_EXIST")
        assert missing.status_code == 404
