"""Tests unitaires des connecteurs STAC (Element84, Planetary Computer SAS, CDSE, erreurs)."""

from __future__ import annotations

import httpx
import pytest

from satviewer.catalogs.connectors import (
    CatalogError,
    CatalogRegistry,
    PlanetaryComputerConnector,
    detect_arco_format,
    normalize_stac_item,
)
from satviewer.catalogs.models import CatalogInfo, StacSearchRequest
from satviewer.config import Settings
from satviewer.infra.cache import LRUCacheStore
from satviewer.security.ssrf import DefaultUrlSecurityGuard


def test_detect_arco_format_covers_all_supported_types() -> None:
    assert detect_arco_format("visual", {"href": "https://x/a.tif", "type": "image/tiff; application=geotiff; profile=cloud-optimized"}) == ("cog", True)
    assert detect_arco_format("visual", {"href": "s3://sentinel-s2-l1c/tiles/31/T/CG/TCI.jp2", "type": "image/jp2"}) == ("jp2", False)
    assert detect_arco_format("product", {"href": "https://x/prod.zarr", "type": "application/vnd+zarr"}) == ("zarr", True)
    assert detect_arco_format("buildings", {"href": "https://x/b.parquet", "type": "application/vnd.apache.parquet"}) == ("geoparquet", False)
    assert detect_arco_format("thumbnail", {"href": "https://x/t.png", "roles": ["thumbnail"]}) == ("thumbnail", True)


def test_normalize_stac_item_extracts_formats_and_cloud_cover() -> None:
    raw = {
        "type": "Feature",
        "id": "S2A_TEST_ITEM",
        "collection": "sentinel-2-l2a",
        "bbox": [1.0, 43.0, 2.0, 44.0],
        "geometry": {"type": "Polygon", "coordinates": [[[1, 43], [2, 43], [2, 44], [1, 44], [1, 43]]]},
        "properties": {"datetime": "2026-06-15T10:30:00Z", "eo:cloud_cover": 4.2},
        "assets": {
            "visual": {"href": "https://bucket.example/visual.tif", "type": "image/tiff; application=geotiff; profile=cloud-optimized"},
            "thumbnail": {"href": "https://bucket.example/thumb.jpg", "roles": ["thumbnail"]},
        },
        "links": [{"rel": "self", "href": "https://stac.example/items/S2A_TEST_ITEM"}],
    }
    item = normalize_stac_item(raw, catalog_id="earth-search")
    assert item.id == "S2A_TEST_ITEM"
    assert item.cloud_cover == 4.2
    assert item.available_formats == ["cog"]
    assert item.thumbnail_url == "https://bucket.example/thumb.jpg"
    assert item.self_href == "https://stac.example/items/S2A_TEST_ITEM"


@pytest.mark.asyncio
async def test_planetary_computer_sas_signing_and_caching() -> None:
    sas_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal sas_calls
        if "/api/sas/v1/token/" in str(request.url):
            sas_calls += 1
            return httpx.Response(200, json={"token": "se=2026-12-31&sp=rl&sig=FAKE_SIG"})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        connector = PlanetaryComputerConnector(
            CatalogInfo(
                id="planetary-computer",
                title="MPC",
                url="https://planetarycomputer.microsoft.com/api/stac/v1",
                provider="planetary-computer",
            ),
            cache=LRUCacheStore(max_entries=32),
            security_guard=DefaultUrlSecurityGuard(resolve_dns=False),
            settings=Settings(),
            http_client=client,
        )
        href = "https://sentinel2l2a01.blob.core.windows.net/sentinel2-l2/scene.tif"
        signed1 = await connector.sign_asset_href(href)
        signed2 = await connector.sign_asset_href(href)

    assert "sig=FAKE_SIG" in signed1
    assert signed1 == signed2
    assert sas_calls == 1  # Token SAS mis en cache


@pytest.mark.asyncio
async def test_stac_search_and_error_handling() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/search"):
            return httpx.Response(
                200,
                json={
                    "type": "FeatureCollection",
                    "numberMatched": 42,
                    "features": [
                        {
                            "type": "Feature",
                            "id": "item-1",
                            "collection": "sentinel-2-l2a",
                            "bbox": [1.0, 43.0, 2.0, 44.0],
                            "geometry": {"type": "Point", "coordinates": [1.5, 43.5]},
                            "properties": {"datetime": "2026-07-01T10:00:00Z", "eo:cloud_cover": 8.0},
                            "assets": {"visual": {"href": "https://cdn.example/v.tif", "type": "image/tiff"}},
                        }
                    ],
                    "links": [{"rel": "next", "href": "https://e84.example/search?token=NEXT123"}],
                },
            )
        if request.url.path.endswith("/collections"):
            return httpx.Response(401, json={"detail": "Unauthorized"})
        return httpx.Response(200, json={"title": "Mock STAC", "conformsTo": ["https://api.stacspec.org/v1.0.0/item-search"]})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        reg = CatalogRegistry(
            settings=Settings(),
            cache=LRUCacheStore(max_entries=32),
            security_guard=DefaultUrlSecurityGuard(resolve_dns=False),
            http_client=client,
        )
        conn = reg.get_connector("earth-search")
        res = await conn.search(
            StacSearchRequest(catalog_id="earth-search", collections=["sentinel-2-l2a"], max_cloud_cover=15)
        )
        assert res.number_returned == 1
        assert res.number_matched == 42
        assert res.next_token == "NEXT123"
        assert len(res.feature_collection["features"]) == 1

        with pytest.raises(CatalogError) as exc_info:
            await conn.get_collections()
        assert exc_info.value.code == "AUTH_REQUIRED"
        assert exc_info.value.status_code == 401


@pytest.mark.asyncio
async def test_stac_pagination_element84_body_next_link() -> None:
    """Valide la pagination STAC POST avec body.next (format AWS Element84 Earth Search)."""
    seen_bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json

        body = _json.loads(request.content.decode("utf-8"))
        seen_bodies.append(body)
        if body.get("next") == "cursor-page-2":
            return httpx.Response(
                200,
                json={
                    "type": "FeatureCollection",
                    "features": [{"type": "Feature", "id": "page2-item", "properties": {}, "assets": {}}],
                    "links": [],
                },
            )
        return httpx.Response(
            200,
            json={
                "type": "FeatureCollection",
                "features": [{"type": "Feature", "id": "page1-item", "properties": {}, "assets": {}}],
                "links": [
                    {
                        "rel": "next",
                        "method": "POST",
                        "href": "https://earth-search.aws.element84.com/v1/search",
                        "merge": False,
                        "body": {"collections": ["sentinel-2-l2a"], "limit": 1, "next": "cursor-page-2"},
                    }
                ],
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        reg = CatalogRegistry(
            settings=Settings(),
            cache=LRUCacheStore(max_entries=32),
            security_guard=DefaultUrlSecurityGuard(resolve_dns=False),
            http_client=client,
        )
        conn = reg.get_connector("earth-search")
        page1 = await conn.search(StacSearchRequest(catalog_id="earth-search", collections=["sentinel-2-l2a"], limit=1))
        assert page1.items[0].id == "page1-item"
        assert page1.next_token == "cursor-page-2"
        assert page1.next_link is not None

        page2 = await conn.search(
            StacSearchRequest(
                catalog_id="earth-search",
                collections=["sentinel-2-l2a"],
                limit=1,
                next_link=page1.next_link,
            )
        )
        assert page2.items[0].id == "page2-item"
        assert page2.next_link is None
        assert seen_bodies[1].get("next") == "cursor-page-2"
