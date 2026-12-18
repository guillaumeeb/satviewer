"""Tests d'intégration de l'API FastAPI (routes, en-têtes Server-Timing/X-Cache, sécurité, frontend)."""

from __future__ import annotations

import io
from pathlib import Path

import morecantile
import pyarrow.ipc as pa_ipc
from fastapi.testclient import TestClient

TMS = morecantile.tms.get("WebMercatorQuad")


def test_health_presets_catalogs_and_frontend_index(test_client: TestClient) -> None:
    health = test_client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert "Server-Timing" in health.headers
    assert "X-Cache" in health.headers

    presets = test_client.get("/api/v1/presets")
    assert presets.status_code == 200
    data = presets.json()
    basemap_ids = [b["id"] for b in data["basemaps"]]
    assert "osm" in basemap_ids
    assert len(basemap_ids) >= 4
    example_scenarios = [e["scenario"] for e in data["examples"]]
    assert {"SC-01", "SC-02", "SC-03", "SC-04"}.issubset(set(example_scenarios))
    sc01 = next(e for e in data["examples"] if e["scenario"] == "SC-01")
    assert "Toulouse" in sc01["title"]
    sc02 = next(e for e in data["examples"] if e["scenario"] == "SC-02")
    assert "Occitanie" in sc02["title"]
    sc04 = next(e for e in data["examples"] if e["scenario"] == "SC-04")
    assert "Pyrénées" in sc04["title"]
    assert sc04["config"]["assets"] == ["red", "green", "swir16"]
    assert sc04["config"]["preset"] == "false-color-snow-cloud"
    sc05 = next(e for e in data["examples"] if e["scenario"] == "SC-05")
    assert "Toulouse" in sc05["title"]
    assert sc05["config"]["source"] == "osm-buildings"
    preset_ids = {p["id"] for p in data["spectral_presets"]}
    assert {
        "visual",
        "ndvi",
        "ndwi",
        "ndsi",
        "false-color-snow-cloud",
        "false-color-swir-snow",
        "false-color-swir2",
    }.issubset(preset_ids)

    catalogs = test_client.get("/api/v1/catalogs")
    assert catalogs.status_code == 200
    cat_ids = {c["id"] for c in catalogs.json()}
    assert {"earth-search", "planetary-computer", "cdse", "eopf-samples"}.issubset(cat_ids)

    index = test_client.get("/")
    assert index.status_code == 200
    for marker in (
        "telemetry-footer",
        "status-bar",
        "btn-clear-layers",
        "btn-toggle-footprints",
        "tab-osm-buildings",
        "osm-buildings-form",
        "btn-load-osm-buildings",
        "btn-stac-prev",
        "btn-stac-next",
        "stac-page-indicator",
        "btn-stac-select-all",
        "stac-mosaic-sort",
        "btn-create-mosaic",
    ):
        assert marker in index.text


def test_cog_api_tile_cache_and_telemetry_headers(
    test_client: TestClient, sample_cog_path: Path
) -> None:
    info = test_client.get("/api/v1/cog/info", params={"url": str(sample_cog_path)})
    assert info.status_code == 200
    assert info.json()["has_overviews"] is True

    tile = TMS.tile(1.5, 43.6, 9)
    r1 = test_client.get(
        f"/api/v1/cog/tiles/{tile.z}/{tile.x}/{tile.y}.png",
        params={"url": str(sample_cog_path)},
    )
    assert r1.status_code == 200
    assert r1.headers["content-type"] == "image/png"
    assert r1.headers["X-Cache"] == "MISS"
    assert "app;dur=" in r1.headers["Server-Timing"]
    assert "X-Overview-Level" in r1.headers

    r2 = test_client.get(
        f"/api/v1/cog/tiles/{tile.z}/{tile.x}/{tile.y}.png",
        params={"url": str(sample_cog_path)},
    )
    assert r2.status_code == 200
    assert r2.headers["X-Cache"] == "HIT"


def test_dem_zarr_geoparquet_and_mosaic_endpoints(
    test_client: TestClient,
    sample_dem_cog_path: Path,
    sample_eopf_zarr_path: Path,
    sample_geoparquet_path: Path,
    sample_adjacent_cogs: tuple[Path, Path],
) -> None:
    # 1. DEM 3D Terrarium
    t_dem = TMS.tile(6.85, 45.85, 10)
    dem_resp = test_client.get(
        f"/api/v1/dem/tiles/{t_dem.z}/{t_dem.x}/{t_dem.y}.png",
        params={"url": str(sample_dem_cog_path)},
    )
    assert dem_resp.status_code == 200
    assert dem_resp.headers["content-type"] == "image/png"

    # 2. Zarr EOPF tree & tile
    z_tree = test_client.get("/api/v1/zarr/tree", params={"url": str(sample_eopf_zarr_path)})
    assert z_tree.status_code == 200
    assert z_tree.json()["is_eopf"] is True

    t_zarr = TMS.tile(5.5, 45.5, 9)
    z_tile = test_client.get(
        f"/api/v1/zarr/tiles/{t_zarr.z}/{t_zarr.x}/{t_zarr.y}.png",
        params={
            "url": str(sample_eopf_zarr_path),
            "group": "measurements/reflectance/r10m",
            "variables": "b04",
            "colormap": "viridis",
        },
    )
    assert z_tile.status_code == 200
    assert z_tile.headers["X-Overview-Level"] in {"r60m", "r20m", "r10m"}

    # 3. GeoParquet -> GeoArrow IPC
    gpq_info = test_client.get("/api/v1/geoparquet/info", params={"url": str(sample_geoparquet_path)})
    assert gpq_info.status_code == 200
    assert gpq_info.json()["num_rows"] == 3

    gpq_arrow = test_client.get("/api/v1/geoparquet/arrow", params={"url": str(sample_geoparquet_path)})
    assert gpq_arrow.status_code == 200
    assert gpq_arrow.headers["content-type"] == "application/vnd.apache.arrow.stream"
    with pa_ipc.open_stream(io.BytesIO(gpq_arrow.content)) as stream:
        assert stream.read_all().num_rows == 3

    # 4. Mosaïque virtuelle
    left_p, right_p = sample_adjacent_cogs
    mos_create = test_client.post(
        "/api/v1/mosaics",
        json={
            "name": "Test Mosaic",
            "sort_strategy": "cloud_asc",
            "default_assets": ["visual"],
            "items": [
                {"id": "l", "bbox": [3.5, 43.0, 4.6, 44.0], "cloud_cover": 2.0, "assets": {"visual": str(left_p)}},
                {"id": "r", "bbox": [4.3, 43.0, 5.5, 44.0], "cloud_cover": 8.0, "assets": {"visual": str(right_p)}},
            ],
        },
    )
    assert mos_create.status_code == 200
    mosaic_id = mos_create.json()["mosaic_id"]

    t_mos = TMS.tile(4.45, 43.5, 9)
    mos_tile = test_client.get(f"/api/v1/mosaics/{mosaic_id}/tiles/{t_mos.z}/{t_mos.x}/{t_mos.y}.png")
    assert mos_tile.status_code == 200


def test_session_credentials_and_ssrf_rejection(test_client: TestClient) -> None:
    # SSRF bloqué proprement en 400 JSON uniforme
    ssrf = test_client.get("/api/v1/cog/info", params={"url": "http://169.254.169.254/latest/meta-data/"})
    assert ssrf.status_code == 400
    assert ssrf.json()["error"]["code"] == "UNSAFE_URL"

    # Credentials session : jamais renvoyés en clair
    store = test_client.post(
        "/api/v1/session/credentials",
        json={"cdse_access_token": "super-secret-token"},
    )
    assert store.status_code == 200
    body = store.json()
    assert "super-secret-token" not in str(body)
    token = body["session_token"]
    assert body["status"]["cdse"] is True

    status = test_client.get("/api/v1/session/status", headers={"X-Session-Token": token})
    assert status.status_code == 200
    assert status.json()["cdse"] is True

    deleted = test_client.delete("/api/v1/session/credentials", headers={"X-Session-Token": token})
    assert deleted.status_code == 200
    assert deleted.json()["cdse"] is False
