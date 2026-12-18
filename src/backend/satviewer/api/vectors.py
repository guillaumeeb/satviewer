"""Routes HTTP pour l'introspection et le streaming GeoArrow de données GeoParquet."""

from __future__ import annotations

import anyio
from fastapi import APIRouter, Depends, Query, Response

from satviewer.api.dependencies import AppServices, get_services, get_session_credentials
from satviewer.arco.models import VectorMetadata
from satviewer.arco.osm_buildings import OsmBuildingsInfo
from satviewer.security.credentials import SessionCredentials

router = APIRouter(prefix="/api/v1/geoparquet", tags=["ARCO Vectors (GeoParquet)"])


def _parse_bbox(raw: str | None) -> tuple[float, float, float, float] | None:
    if not raw:
        return None
    parts = [float(p) for p in raw.split(",")]
    if len(parts) != 4:
        raise ValueError("Le paramètre bbox doit contenir exactement 4 valeurs : minx,miny,maxx,maxy.")
    return (parts[0], parts[1], parts[2], parts[3])


@router.get("/info", response_model=VectorMetadata)
async def geoparquet_info(
    url: str = Query(...),
    catalog_id: str | None = Query(default=None),
    services: AppServices = Depends(get_services),
    credentials: SessionCredentials = Depends(get_session_credentials),
) -> VectorMetadata:
    """Inspecte un fichier GeoParquet distant (CRS, emprise, schéma des colonnes, statistiques)."""
    signed_url = await services.catalogs.sign_if_needed(
        url, catalog_id=catalog_id, credentials=credentials
    )
    return await anyio.to_thread.run_sync(services.geoparquet_reader.inspect, signed_url)


@router.get("/arrow")
async def geoparquet_arrow(
    url: str = Query(...),
    bbox: str | None = Query(default=None),
    columns: str | None = Query(default=None),
    limit: int = Query(default=100_000, ge=1, le=250_000),
    catalog_id: str | None = Query(default=None),
    services: AppServices = Depends(get_services),
    credentials: SessionCredentials = Depends(get_session_credentials),
) -> Response:
    """Retourne un flux binaire GeoArrow (Apache Arrow IPC Stream) pour deck.gl / lonboard."""
    signed_url = await services.catalogs.sign_if_needed(
        url, catalog_id=catalog_id, credentials=credentials
    )
    parsed_bbox = _parse_bbox(bbox)
    col_list = [c.strip() for c in columns.split(",") if c.strip()] if columns else None

    def _run() -> bytes:
        return services.geoparquet_reader.query_geoarrow(
            signed_url,
            bbox=parsed_bbox,
            columns=col_list,
            limit=limit,
        )

    payload = await anyio.to_thread.run_sync(_run)
    return Response(
        content=payload,
        media_type="application/vnd.apache.arrow.stream",
        headers={"Cache-Control": "public, max-age=120"},
    )


@router.get("/osm-buildings/info", response_model=OsmBuildingsInfo)
async def osm_buildings_info(
    bbox: str = Query(..., description="Emprise WGS84 : minx,miny,maxx,maxy"),
    services: AppServices = Depends(get_services),
) -> OsmBuildingsInfo:
    """Résout les partitions GeoParquet 1.1 Overture/OSM Buildings couvrant une emprise."""
    parsed_bbox = _parse_bbox(bbox)
    assert parsed_bbox is not None
    return await anyio.to_thread.run_sync(services.osm_buildings.resolve_partitions, parsed_bbox)


@router.get("/osm-buildings/arrow")
async def osm_buildings_arrow(
    bbox: str = Query(..., description="Emprise WGS84 : minx,miny,maxx,maxy"),
    limit: int = Query(default=100_000, ge=1, le=250_000),
    min_height: float | None = Query(default=None, ge=0.0),
    services: AppServices = Depends(get_services),
) -> Response:
    """Streame les bâtiments OSM/Overture (GeoParquet 1.1) en binaire GeoArrow IPC pour deck.gl."""
    parsed_bbox = _parse_bbox(bbox)
    assert parsed_bbox is not None

    def _run() -> tuple[bytes, int, OsmBuildingsInfo]:
        return services.osm_buildings.query_geoarrow(
            parsed_bbox,
            limit=limit,
            min_height=min_height,
        )

    payload, count, info = await anyio.to_thread.run_sync(_run)
    return Response(
        content=payload,
        media_type="application/vnd.apache.arrow.stream",
        headers={
            "Cache-Control": "public, max-age=300",
            "X-Feature-Count": str(count),
            "X-Overture-Release": info.release,
            "X-Parquet-Source": info.partitions[0].parquet_url if info.partitions else "",
        },
    )
