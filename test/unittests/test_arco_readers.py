"""Tests unitaires des lecteurs ARCO (COG, Zarr EOPF, GeoParquet/GeoArrow, Mosaïque)."""

from __future__ import annotations

import io
from pathlib import Path

import morecantile
import numpy as np
import pyarrow.ipc as pa_ipc
import pytest
from PIL import Image

from satviewer.arco.cog import CogReader, compute_safe_minzoom
from satviewer.arco.geoparquet import GeoParquetReader
from satviewer.arco.models import TileRenderParams
from satviewer.arco.zarr_reader import ZarrReader
from satviewer.catalogs.connectors import CatalogRegistry
from satviewer.config import Settings
from satviewer.infra.cache import LRUCacheStore
from satviewer.mosaics.service import MosaicCreateRequest, MosaicItemInput, MosaicService
from satviewer.security.ssrf import DefaultUrlSecurityGuard

TMS = morecantile.tms.get("WebMercatorQuad")


def _make_guard(paths: list[Path]) -> DefaultUrlSecurityGuard:
    roots = list({str(p.parent) for p in paths})
    return DefaultUrlSecurityGuard(allowed_local_roots=roots, resolve_dns=False)


def test_cog_reader_inspect_overviews_tile_ndvi_and_point(
    sample_cog_path: Path,
    sample_ndvi_cogs: dict[str, Path],
) -> None:
    settings = Settings()
    cache = LRUCacheStore(max_entries=64)
    guard = _make_guard([sample_cog_path, sample_ndvi_cogs["red"]])
    reader = CogReader(cache=cache, security_guard=guard, settings=settings)

    meta = reader.inspect(str(sample_cog_path))
    assert meta.has_overviews is True
    assert meta.overviews == [2, 4, 8]
    assert meta.crs == "EPSG:4326"

    tile = TMS.tile(1.5, 43.6, 9)
    res = reader.read_tile(str(sample_cog_path), tile.z, tile.x, tile.y, TileRenderParams())
    assert res is not None
    assert res.media_type == "image/png"
    assert res.cache_status == "MISS"

    # Deuxième appel identique -> cache HIT
    res_cached = reader.read_tile(str(sample_cog_path), tile.z, tile.x, tile.y, TileRenderParams())
    assert res_cached is not None
    assert res_cached.cache_status == "HIT"

    # Multi-assets NDVI
    ndvi_res = reader.read_tile(
        "",
        tile.z,
        tile.x,
        tile.y,
        TileRenderParams(expression="(nir - red) / (nir + red)", colormap="rdylgn", rescale=[(-0.2, 0.9)]),
        asset_urls={"nir": str(sample_ndvi_cogs["nir"]), "red": str(sample_ndvi_cogs["red"])},
    )
    assert ndvi_res is not None
    assert len(ndvi_res.content) > 100

    # Point query retourne des valeurs numériques cohérentes
    pt = reader.point_query(str(sample_cog_path), 1.6, 43.5)
    assert pt.values["red"] is not None and pt.values["blue"] == 120.0


def test_safe_minzoom_guardrail_protects_large_raster_without_overviews() -> None:
    minzoom = compute_safe_minzoom(
        bounds_wgs84=(0.0, 40.0, 10.0, 50.0),
        width=20_000,
        height=20_000,
        overviews=[],
        max_source_pixels_per_tile=1_048_576,
    )
    assert minzoom >= 7


def test_dem_terrarium_tile_encoding(sample_dem_cog_path: Path) -> None:
    reader = CogReader(
        cache=LRUCacheStore(max_entries=32),
        security_guard=_make_guard([sample_dem_cog_path]),
        settings=Settings(),
    )
    tile = TMS.tile(6.85, 45.85, 10)
    res = reader.read_dem_terrarium_tile(str(sample_dem_cog_path), tile.z, tile.x, tile.y)
    assert res is not None
    rgb = np.asarray(Image.open(io.BytesIO(res.content)), dtype=np.float64)
    elev = (rgb[:, :, 0] * 256.0 + rgb[:, :, 1] + rgb[:, :, 2] / 256.0) - 32768.0
    assert float(np.max(elev)) > 3500.0


def test_zarr_eopf_tree_multiresolution_and_point(sample_eopf_zarr_path: Path) -> None:
    reader = ZarrReader(
        cache=LRUCacheStore(max_entries=64),
        security_guard=_make_guard([sample_eopf_zarr_path]),
        settings=Settings(),
    )
    tree = reader.inspect_tree(str(sample_eopf_zarr_path))
    assert tree.is_eopf is True
    assert set(tree.multiscale_levels) == {"r10m", "r20m", "r60m"}
    assert any(v.name == "b04" for v in tree.flat_variables)

    # Zoom faible -> niveau grossier r60m ; zoom fort -> niveau fin r10m
    tile_low = TMS.tile(5.5, 45.5, 8)
    res_low = reader.read_tile(
        str(sample_eopf_zarr_path),
        tile_low.z,
        tile_low.x,
        tile_low.y,
        TileRenderParams(group="measurements/reflectance/r10m", variables=["b04"], colormap="viridis"),
    )
    assert res_low is not None
    assert res_low.overview_level == "r60m"

    tile_high = TMS.tile(5.5, 45.5, 14)
    res_high = reader.read_tile(
        str(sample_eopf_zarr_path),
        tile_high.z,
        tile_high.x,
        tile_high.y,
        TileRenderParams(
            group="measurements/reflectance/r10m",
            variables=["b04", "b03", "b02"],
            rescale=[(0.0, 0.4), (0.0, 0.4), (0.0, 0.4)],
        ),
    )
    assert res_high is not None
    assert res_high.overview_level == "r10m"

    pt = reader.point_query(
        str(sample_eopf_zarr_path),
        5.5,
        45.5,
        group="measurements/reflectance/r10m",
        variables=["b04", "b03"],
    )
    assert pt.values["b03"] == pytest.approx(0.22, abs=1e-3)


def test_geoparquet_inspect_and_geoarrow_bbox_pruning(sample_geoparquet_path: Path) -> None:
    reader = GeoParquetReader(
        cache=LRUCacheStore(max_entries=16),
        security_guard=_make_guard([sample_geoparquet_path]),
        settings=Settings(),
    )
    meta = reader.inspect(str(sample_geoparquet_path))
    assert meta.num_rows == 3
    assert meta.has_bbox_column is True
    assert any(c.name == "score" and c.is_numeric for c in meta.columns)

    # Bbox autour de Toulouse uniquement -> ne doit renvoyer qu'1 entité
    ipc_bytes = reader.query_geoarrow(
        str(sample_geoparquet_path),
        bbox=(0.9, 42.9, 1.6, 43.6),
        columns=["name", "score"],
    )
    with pa_ipc.open_stream(io.BytesIO(ipc_bytes)) as stream:
        table = stream.read_all()

    assert table.num_rows == 1
    assert table["name"].to_pylist() == ["Toulouse"]
    geom_field = table.schema.field("geometry")
    assert geom_field.metadata[b"ARROW:extension:name"] == b"geoarrow.wkb"


@pytest.mark.asyncio
async def test_mosaic_service_fills_nodata_seamlessly(
    sample_adjacent_cogs: tuple[Path, Path],
) -> None:
    left_path, right_path = sample_adjacent_cogs
    cache = LRUCacheStore(max_entries=64)
    guard = _make_guard([left_path, right_path])
    settings = Settings()
    cog_reader = CogReader(cache=cache, security_guard=guard, settings=settings)
    catalogs = CatalogRegistry(settings=settings, cache=cache, security_guard=guard)
    service = MosaicService(
        cache=cache, cog_reader=cog_reader, catalog_registry=catalogs, settings=settings
    )

    mosaic = service.create_mosaic(
        MosaicCreateRequest(
            name="Mosaïque Sud",
            sort_strategy="selection_order",
            default_assets=["visual"],
            items=[
                MosaicItemInput(
                    id="left",
                    bbox=(3.5, 43.0, 4.6, 44.0),
                    cloud_cover=5.0,
                    assets={"visual": str(left_path)},
                ),
                MosaicItemInput(
                    id="right",
                    bbox=(4.3, 43.0, 5.5, 44.0),
                    cloud_cover=10.0,
                    assets={"visual": str(right_path)},
                ),
            ],
        )
    )
    assert mosaic.item_count == 2
    assert mosaic.bounds_wgs84 == (3.5, 43.0, 5.5, 44.0)

    # Tuile centrée sur la zone de jonction [4.3..4.6] où left a du nodata sur son bord est
    tile = TMS.tile(4.45, 43.5, 9)
    res = await service.read_tile(mosaic.mosaic_id, tile.z, tile.x, tile.y, TileRenderParams())
    assert res is not None
    rgba = np.asarray(Image.open(io.BytesIO(res.content)))
    # La majorité des pixels doivent être remplis (alpha = 255) sans trou noir à la couture
    assert float(np.mean(rgba[:, :, 3] == 255)) > 0.95


def test_zarr_v3_sharded_blosc_decoding_pipeline() -> None:
    """Valide le décodage Zarr v3 Blosc + endianness utilisé par les produits Copernicus EOPF v3."""
    from numcodecs import Blosc

    from satviewer.arco.zarr_v3 import _decode_bytes_pipeline

    raw_arr = np.arange(16, dtype="<u2").reshape((4, 4))
    compressed = bytes(Blosc(cname="zstd", clevel=3, shuffle=Blosc.SHUFFLE).encode(raw_arr.tobytes()))
    codecs = [
        {"name": "bytes", "configuration": {"endian": "little"}},
        {"name": "blosc", "configuration": {"cname": "zstd", "clevel": 3, "shuffle": "shuffle"}},
    ]
    decoded = _decode_bytes_pipeline(compressed, codecs, (4, 4), np.dtype("uint16"))
    assert np.array_equal(decoded, raw_arr)


def test_osm_buildings_service_bbox_guardrail_and_partition_resolution(
    sample_geoparquet_path: Path,
) -> None:
    """Valide le garde-fou d'emprise et la résolution de partition Overture/OSM Buildings (hors ligne)."""
    import httpx

    from satviewer.arco.cog import ArcoReadError
    from satviewer.arco.osm_buildings import OsmBuildingsService

    def handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if u.endswith("/catalog.json"):
            return httpx.Response(200, json={"latest": "2026-12-16.0"})
        if u.endswith("/collection.json"):
            return httpx.Response(
                200,
                json={
                    "extent": {"spatial": {"bbox": [[-180, -90, 180, 90], [0.5, 42.5, 2.0, 44.0]]}},
                    "links": [{"rel": "item", "href": "https://stac.overturemaps.org/2026-12-16.0/buildings/building/00000/00000.json"}],
                },
            )
        return httpx.Response(
            200,
            json={
                "id": "part-00000",
                "assets": {"azure": {"href": str(sample_geoparquet_path)}},
            },
        )

    cache = LRUCacheStore(max_entries=32)
    reader = GeoParquetReader(
        cache=cache,
        security_guard=_make_guard([sample_geoparquet_path]),
        settings=Settings(),
    )
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        svc = OsmBuildingsService(
            cache=cache,
            geoparquet_reader=reader,
            settings=Settings(),
            http_client=client,
        )
        # Bbox trop grande -> refusée proprement en 400
        with pytest.raises(ArcoReadError) as exc_info:
            svc.resolve_partitions((0.0, 40.0, 5.0, 45.0))
        assert exc_info.value.code == "OSM_BBOX_TOO_LARGE"
        assert exc_info.value.status_code == 400

        # Bbox locale -> résout la partition et streame GeoArrow
        ipc_bytes, count, info = svc.query_geoarrow((1.0, 43.0, 1.4, 43.4), limit=100)
        assert info.release == "2026-12-16.0"
        assert len(info.partitions) == 1
        assert count == 1
        assert len(ipc_bytes) > 0
