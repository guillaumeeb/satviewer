"""Fixtures partagées hors ligne générant de vrais fichiers ARCO synthétiques (COG, DEM, Zarr EOPF, GeoParquet)."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import rasterio
import zarr
from fastapi.testclient import TestClient
from rasterio.enums import Resampling
from rasterio.transform import from_bounds
from shapely import to_wkb
from shapely.geometry import Polygon

from satviewer.config import Settings
from satviewer.main import create_app


@pytest.fixture(scope="session")
def sample_cog_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Crée un COG RGB synthétique géoréférencé (région Toulouse) avec overviews 2, 4, 8."""
    base = tmp_path_factory.mktemp("arco_cog")
    path = base / "sentinel2_visual.tif"
    width, height = 256, 256
    transform = from_bounds(1.0, 43.2, 2.0, 44.0, width, height)

    x_grad = np.linspace(40, 220, width, dtype=np.uint8)
    y_grad = np.linspace(30, 200, height, dtype=np.uint8)
    r = np.tile(x_grad, (height, 1))
    g = np.tile(y_grad[:, np.newaxis], (1, width))
    b = np.full((height, width), 120, dtype=np.uint8)
    # Coin supérieur gauche mis en nodata (0) pour tester la transparence
    r[:32, :32] = 0
    g[:32, :32] = 0
    b[:32, :32] = 0

    profile = {
        "driver": "GTiff",
        "height": height,
        "width": width,
        "count": 3,
        "dtype": "uint8",
        "crs": "EPSG:4326",
        "transform": transform,
        "tiled": True,
        "blockxsize": 128,
        "blockysize": 128,
        "nodata": 0,
    }
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(r, 1)
        dst.write(g, 2)
        dst.write(b, 3)
        dst.set_band_description(1, "red")
        dst.set_band_description(2, "green")
        dst.set_band_description(3, "blue")
        dst.build_overviews([2, 4, 8], Resampling.average)
        dst.update_tags(ns="rio_overview", resampling="average")
    return path


@pytest.fixture(scope="session")
def sample_ndvi_cogs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Crée deux COG mono-bande (red et nir) pour valider le calcul NDVI multi-assets."""
    base = tmp_path_factory.mktemp("arco_ndvi")
    width, height = 128, 128
    transform = from_bounds(1.0, 43.2, 2.0, 44.0, width, height)
    red_arr = np.full((height, width), 1000, dtype=np.uint16)
    nir_arr = np.full((height, width), 3000, dtype=np.uint16)  # NDVI attendu = (3000-1000)/4000 = 0.5

    paths: dict[str, Path] = {}
    for name, data in (("red", red_arr), ("nir", nir_arr)):
        p = base / f"{name}.tif"
        with rasterio.open(
            p,
            "w",
            driver="GTiff",
            height=height,
            width=width,
            count=1,
            dtype="uint16",
            crs="EPSG:4326",
            transform=transform,
            tiled=True,
            nodata=0,
        ) as dst:
            dst.write(data, 1)
            dst.build_overviews([2, 4], Resampling.average)
        paths[name] = p
    return paths


@pytest.fixture(scope="session")
def sample_dem_cog_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Crée un MNT COG synthétique (Alpes / Mont-Blanc, 500m -> 4800m)."""
    base = tmp_path_factory.mktemp("arco_dem")
    path = base / "cop_dem_alps.tif"
    width, height = 128, 128
    transform = from_bounds(6.5, 45.6, 7.2, 46.1, width, height)
    yy, xx = np.mgrid[0:height, 0:width]
    dist = np.sqrt(((xx - width / 2) / (width / 2)) ** 2 + ((yy - height / 2) / (height / 2)) ** 2)
    elev = np.clip(4800.0 - dist * 3500.0, 500.0, 4800.0).astype(np.float32)

    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=height,
        width=width,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=transform,
        tiled=True,
        nodata=-9999.0,
    ) as dst:
        dst.write(elev, 1)
        dst.build_overviews([2, 4], Resampling.bilinear)
    return path


@pytest.fixture(scope="session")
def sample_adjacent_cogs(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """Crée deux COG adjacents avec zone de recouvrement (SC-04 mosaïque)."""
    base = tmp_path_factory.mktemp("arco_mosaic")
    left_path = base / "tile_left.tif"
    right_path = base / "tile_right.tif"
    width, height = 128, 128

    # Tuile gauche [3.5..4.6, 43.0..44.0], moitié droite en nodata pour tester le remplissage
    left_data = np.full((3, height, width), 180, dtype=np.uint8)
    left_data[:, :, 96:] = 0
    with rasterio.open(
        left_path,
        "w",
        driver="GTiff",
        height=height,
        width=width,
        count=3,
        dtype="uint8",
        crs="EPSG:4326",
        transform=from_bounds(3.5, 43.0, 4.6, 44.0, width, height),
        tiled=True,
        nodata=0,
    ) as dst:
        dst.write(left_data)
        dst.build_overviews([2, 4], Resampling.average)

    # Tuile droite [4.3..5.5, 43.0..44.0], valeur distincte 90
    right_data = np.full((3, height, width), 90, dtype=np.uint8)
    with rasterio.open(
        right_path,
        "w",
        driver="GTiff",
        height=height,
        width=width,
        count=3,
        dtype="uint8",
        crs="EPSG:4326",
        transform=from_bounds(4.3, 43.0, 5.5, 44.0, width, height),
        tiled=True,
        nodata=0,
    ) as dst:
        dst.write(right_data)
        dst.build_overviews([2, 4], Resampling.average)

    return left_path, right_path


@pytest.fixture(scope="session")
def sample_eopf_zarr_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Crée un store Zarr v2 reproduisant la hiérarchie Copernicus EOPF (r60m, r20m, r10m)."""
    base = tmp_path_factory.mktemp("arco_zarr")
    store_path = base / "S2A_EOPF_SAMPLE.zarr"
    root = zarr.open_group(str(store_path), mode="w")
    root.attrs["stac_discovery"] = {
        "properties": {"proj:epsg": 4326, "platform": "sentinel-2a"},
    }
    refl = root.create_group("measurements").create_group("reflectance")

    # Trois résolutions emboîtées sur la même emprise [5.0..6.0, 45.0..46.0]
    for res_name, size in (("r60m", 32), ("r20m", 64), ("r10m", 128)):
        grp = refl.create_group(res_name)
        grp.attrs["proj:epsg"] = 4326
        x_coords = np.linspace(5.0, 6.0, size, dtype=np.float64)
        y_coords = np.linspace(46.0, 45.0, size, dtype=np.float64)

        x_arr = grp.create_dataset("x", data=x_coords, chunks=(size,))
        x_arr.attrs["_ARRAY_DIMENSIONS"] = ["x"]
        y_arr = grp.create_dataset("y", data=y_coords, chunks=(size,))
        y_arr.attrs["_ARRAY_DIMENSIONS"] = ["y"]

        # Valeurs synthétiques distinctes par bande
        b04 = np.linspace(0.05, 0.35, size * size, dtype=np.float32).reshape((size, size))
        b03 = np.full((size, size), 0.22, dtype=np.float32)
        b02 = np.full((size, size), 0.12, dtype=np.float32)
        for name, arr_data in (("b04", b04), ("b03", b03), ("b02", b02)):
            ds = grp.create_dataset(name, data=arr_data, chunks=(32, 32), fill_value=np.nan)
            ds.attrs["_ARRAY_DIMENSIONS"] = ["y", "x"]

    zarr.consolidate_metadata(str(store_path))
    return store_path


@pytest.fixture(scope="session")
def sample_geoparquet_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Crée un fichier GeoParquet v1.1 avec colonne bbox struct (pruning) et métadonnées geo."""
    base = tmp_path_factory.mktemp("arco_gpq")
    path = base / "parcels.parquet"

    polys = [
        Polygon([(1.0, 43.0), (1.5, 43.0), (1.5, 43.5), (1.0, 43.5), (1.0, 43.0)]),
        Polygon([(2.0, 44.0), (2.5, 44.0), (2.5, 44.5), (2.0, 44.5), (2.0, 44.0)]),
        Polygon([(6.5, 45.5), (7.0, 45.5), (7.0, 46.0), (6.5, 46.0), (6.5, 45.5)]),
    ]
    wkbs = [to_wkb(p) for p in polys]
    bboxes = [
        {"xmin": b[0], "ymin": b[1], "xmax": b[2], "ymax": b[3]}
        for b in (p.bounds for p in polys)
    ]

    geo_meta = {
        "version": "1.1.0",
        "primary_column": "geometry",
        "columns": {
            "geometry": {
                "encoding": "WKB",
                "geometry_types": ["Polygon"],
                "bbox": [1.0, 43.0, 7.0, 46.0],
                "covering": {
                    "bbox": {
                        "xmin": ["bbox", "xmin"],
                        "ymin": ["bbox", "ymin"],
                        "xmax": ["bbox", "xmax"],
                        "ymax": ["bbox", "ymax"],
                    }
                },
            }
        },
    }

    table = pa.table(
        {
            "geometry": pa.array(wkbs, type=pa.binary()),
            "bbox": pa.array(
                bboxes,
                type=pa.struct(
                    [
                        ("xmin", pa.float64()),
                        ("ymin", pa.float64()),
                        ("xmax", pa.float64()),
                        ("ymax", pa.float64()),
                    ]
                ),
            ),
            "name": pa.array(["Toulouse", "Cahors", "Chamonix"]),
            "score": pa.array([42.5, 78.0, 95.2], type=pa.float64()),
        }
    )
    table = table.replace_schema_metadata({b"geo": json.dumps(geo_meta).encode("utf-8")})
    pq.write_table(table, path, row_group_size=1)
    return path


@pytest.fixture()
def test_client(
    sample_cog_path: Path,
    sample_ndvi_cogs: dict[str, Path],
    sample_dem_cog_path: Path,
    sample_adjacent_cogs: tuple[Path, Path],
    sample_eopf_zarr_path: Path,
    sample_geoparquet_path: Path,
) -> TestClient:
    """Client HTTP FastAPI configuré avec liste blanche sur les fixtures locales de test."""
    allowed_roots = list(
        {
            str(sample_cog_path.parent),
            str(sample_ndvi_cogs["red"].parent),
            str(sample_dem_cog_path.parent),
            str(sample_adjacent_cogs[0].parent),
            str(sample_eopf_zarr_path.parent),
            str(sample_geoparquet_path.parent),
        }
    )
    settings = Settings(
        allow_private_urls=False,
        allowed_local_roots=allowed_roots,
        log_level="WARNING",
    )
    app = create_app(settings)
    return TestClient(app)
