"""Tests de validation / acceptation alignés sur SC-01..SC-07 et US-PERF-01..04."""

from __future__ import annotations

import io
from pathlib import Path

import morecantile
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

TMS = morecantile.tms.get("WebMercatorQuad")


def test_sc01_sentinel2_cog_ndvi_overviews_and_inspection(
    test_client: TestClient,
    sample_cog_path: Path,
    sample_ndvi_cogs: dict[str, Path],
) -> None:
    """SC-01 : COG Sentinel-2 L2A avec overviews, NDVI et inspection ponctuelle."""
    meta = test_client.get("/api/v1/cog/info", params={"url": str(sample_cog_path)}).json()
    assert meta["has_overviews"] is True
    assert len(meta["overviews"]) >= 3

    tile = TMS.tile(1.5, 43.6, 10)
    rgb = test_client.get(
        f"/api/v1/cog/tiles/{tile.z}/{tile.x}/{tile.y}.png",
        params={"url": str(sample_cog_path)},
    )
    assert rgb.status_code == 200

    ndvi = test_client.get(
        f"/api/v1/cog/tiles/{tile.z}/{tile.x}/{tile.y}.png",
        params=[
            ("asset_url", f"nir={sample_ndvi_cogs['nir']}"),
            ("asset_url", f"red={sample_ndvi_cogs['red']}"),
            ("expression", "(nir - red) / (nir + red)"),
            ("colormap", "rdylgn"),
            ("rescale", "-0.2,0.9"),
        ],
    )
    assert ndvi.status_code == 200

    pt = test_client.get(
        "/api/v1/cog/point",
        params=[
            ("lon", "1.5"),
            ("lat", "43.6"),
            ("asset_url", f"nir={sample_ndvi_cogs['nir']}"),
            ("asset_url", f"red={sample_ndvi_cogs['red']}"),
        ],
    ).json()
    assert pt["values"]["nir"] == 3000.0
    assert pt["values"]["red"] == 1000.0


def test_sc02_copernicus_eopf_zarr_multiresolution(
    test_client: TestClient,
    sample_eopf_zarr_path: Path,
) -> None:
    """SC-02 : Introspection EOPF Zarr, sélection d'overview selon le zoom et point query."""
    tree = test_client.get("/api/v1/zarr/tree", params={"url": str(sample_eopf_zarr_path)}).json()
    assert tree["is_eopf"] is True
    assert set(tree["multiscale_levels"]) == {"r10m", "r20m", "r60m"}

    t_far = TMS.tile(5.5, 45.5, 8)
    r_far = test_client.get(
        f"/api/v1/zarr/tiles/{t_far.z}/{t_far.x}/{t_far.y}.png",
        params={"url": str(sample_eopf_zarr_path), "group": "measurements/reflectance/r10m", "variables": "b04", "colormap": "viridis"},
    )
    assert r_far.status_code == 200
    assert r_far.headers["X-Overview-Level"] == "r60m"

    t_near = TMS.tile(5.5, 45.5, 14)
    r_near = test_client.get(
        f"/api/v1/zarr/tiles/{t_near.z}/{t_near.x}/{t_near.y}.png",
        params={"url": str(sample_eopf_zarr_path), "group": "measurements/reflectance/r10m", "variables": "b04,b03,b02"},
    )
    assert r_near.status_code == 200
    assert r_near.headers["X-Overview-Level"] == "r10m"

    pt = test_client.get(
        "/api/v1/zarr/point",
        params={
            "url": str(sample_eopf_zarr_path),
            "lon": 5.5,
            "lat": 45.5,
            "group": "measurements/reflectance/r10m",
            "variables": "b03",
        },
    ).json()
    assert pt["values"]["b03"] == pytest.approx(0.22, abs=1e-3)


def test_sc03_mnt_3d_terrarium_and_altitude_inspection(
    test_client: TestClient,
    sample_dem_cog_path: Path,
) -> None:
    """SC-03 : Encodage MNT Terrarium 3D fidèle + interrogation d'altitude au sommet."""
    t_peak = TMS.tile(6.85, 45.85, 11)
    resp = test_client.get(
        f"/api/v1/dem/tiles/{t_peak.z}/{t_peak.x}/{t_peak.y}.png",
        params={"url": str(sample_dem_cog_path)},
    )
    assert resp.status_code == 200
    rgb = np.asarray(Image.open(io.BytesIO(resp.content)), dtype=np.float64)
    elev = (rgb[:, :, 0] * 256.0 + rgb[:, :, 1] + rgb[:, :, 2] / 256.0) - 32768.0
    assert float(np.max(elev)) > 4000.0

    pt = test_client.get(
        "/api/v1/cog/point",
        params={"url": str(sample_dem_cog_path), "lon": 6.85, "lat": 45.85},
    ).json()
    assert pt["values"]["b1"] > 4000.0


def test_sc04_mosaic_adjacent_products(
    test_client: TestClient,
    sample_adjacent_cogs: tuple[Path, Path],
) -> None:
    """SC-04 : Mosaïque de produits adjacents sans couture nodata et point query cohérent."""
    left_p, right_p = sample_adjacent_cogs
    created = test_client.post(
        "/api/v1/mosaics",
        json={
            "name": "Mosaïque Validation",
            "sort_strategy": "selection_order",
            "default_assets": ["visual"],
            "items": [
                {"id": "left", "bbox": [3.5, 43.0, 4.6, 44.0], "assets": {"visual": str(left_p)}},
                {"id": "right", "bbox": [4.3, 43.0, 5.5, 44.0], "assets": {"visual": str(right_p)}},
            ],
        },
    ).json()
    mid = created["mosaic_id"]

    t_seam = TMS.tile(4.45, 43.5, 9)
    tile_resp = test_client.get(f"/api/v1/mosaics/{mid}/tiles/{t_seam.z}/{t_seam.x}/{t_seam.y}.png")
    assert tile_resp.status_code == 200
    rgba = np.asarray(Image.open(io.BytesIO(tile_resp.content)))
    assert float(np.mean(rgba[:, :, 3] == 255)) > 0.95

    pt_right = test_client.get(f"/api/v1/mosaics/{mid}/point", params={"lon": 5.0, "lat": 43.5}).json()
    assert pt_right["values"]["b1"] == 90.0


def test_sc07_telemetry_headers_and_bottom_bar_contract(
    test_client: TestClient,
    sample_cog_path: Path,
) -> None:
    """SC-07 & US-PERF-01..04 : Vérifie les en-têtes télémétrie HTTP et les éléments UI du bandeau bas."""
    html = test_client.get("/").text
    for expected_id in (
        'id="telemetry-footer"',
        'id="status-bar"',
        'id="telemetry-drawer"',
        'id="stat-stac"',
        'id="stat-tiles"',
        'id="stat-view"',
        'id="stat-cache"',
        'id="stat-direct"',
        'id="stat-errors"',
        'id="btn-telemetry-reset"',
    ):
        assert expected_id in html

    css = test_client.get("/static/css/styles.css").text
    assert "max-height: 36px" in css
    assert "max-height: 220px" in css

    tile = TMS.tile(1.5, 43.6, 9)
    r_miss = test_client.get(
        f"/api/v1/cog/tiles/{tile.z}/{tile.x}/{tile.y}.png",
        params={"url": str(sample_cog_path)},
    )
    assert "Server-Timing" in r_miss.headers
    assert r_miss.headers["X-Cache"] == "MISS"
    assert "Server-Timing" in r_miss.headers["Access-Control-Expose-Headers"]

    r_hit = test_client.get(
        f"/api/v1/cog/tiles/{tile.z}/{tile.x}/{tile.y}.png",
        params={"url": str(sample_cog_path)},
    )
    assert r_hit.headers["X-Cache"] == "HIT"


@pytest.mark.online
def test_online_element84_search_live(test_client: TestClient) -> None:
    """Test d'intégration en ligne optionnel (`pytest -m online`) sur AWS Element84 Earth Search."""
    resp = test_client.post(
        "/api/v1/catalogs/search",
        json={
            "catalog_id": "earth-search",
            "collections": ["sentinel-2-l2a"],
            "bbox": [1.2, 43.4, 1.7, 43.8],
            "max_cloud_cover": 20,
            "limit": 2,
        },
    )
    assert resp.status_code == 200
    assert resp.json()["number_returned"] >= 1
