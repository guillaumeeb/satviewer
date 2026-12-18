"""Routes HTTP pour les mosaïques virtuelles multi-produits adjacents."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Response

from satviewer.api.dependencies import AppServices, get_services, get_session_credentials
from satviewer.api.tiles import _parse_rescale
from satviewer.arco.models import PointQueryResult, TileRenderParams
from satviewer.mosaics.service import MosaicCreateRequest, MosaicDefinition, SortStrategy
from satviewer.security.credentials import SessionCredentials

router = APIRouter(prefix="/api/v1/mosaics", tags=["Virtual Mosaics"])


@router.post("", response_model=MosaicDefinition)
async def create_mosaic(
    payload: MosaicCreateRequest,
    services: AppServices = Depends(get_services),
) -> MosaicDefinition:
    """Enregistre une mosaïque virtuelle à partir d'items STAC sélectionnés."""
    return services.mosaics.create_mosaic(payload)


@router.get("/{mosaic_id}", response_model=MosaicDefinition)
async def get_mosaic(
    mosaic_id: str,
    services: AppServices = Depends(get_services),
) -> MosaicDefinition:
    """Retourne les métadonnées d'une mosaïque virtuelle active."""
    return services.mosaics.get_mosaic(mosaic_id)


@router.get("/{mosaic_id}/tiles/{z}/{x}/{y}.{ext}")
async def mosaic_tile(
    mosaic_id: str,
    z: int,
    x: int,
    y: int,
    ext: str,
    assets: str | None = Query(default=None),
    expression: str | None = Query(default=None),
    colormap: str | None = Query(default=None),
    rescale: list[str] | None = Query(default=None),
    resampling: str = Query(default="bilinear"),
    sort_strategy: SortStrategy | None = Query(default=None),
    tile_size: int = Query(default=256, ge=64, le=512),
    services: AppServices = Depends(get_services),
    credentials: SessionCredentials = Depends(get_session_credentials),
) -> Response:
    """Sert une tuile raster dynamique de la mosaïque (filtrage spatial + remplissage nodata)."""
    asset_list = [a.strip() for a in assets.split(",") if a.strip()] if assets else None
    params = TileRenderParams(
        assets=asset_list,
        expression=expression,
        colormap=colormap,
        rescale=_parse_rescale(rescale),
        resampling=resampling,
        tile_size=tile_size,
        output_format="webp" if ext.lower() == "webp" else "png",
    )
    tile = await services.mosaics.read_tile(
        mosaic_id,
        z,
        x,
        y,
        params,
        sort_strategy=sort_strategy,
        credentials=credentials,
    )
    if tile is None:
        return Response(status_code=204)

    return Response(
        content=tile.content,
        media_type=tile.media_type,
        headers={"Cache-Control": "public, max-age=600"},
    )


@router.get("/{mosaic_id}/point", response_model=PointQueryResult)
async def mosaic_point(
    mosaic_id: str,
    lon: float = Query(...),
    lat: float = Query(...),
    assets: str | None = Query(default=None),
    services: AppServices = Depends(get_services),
    credentials: SessionCredentials = Depends(get_session_credentials),
) -> PointQueryResult:
    """Interroge la valeur au point (lon, lat) dans la mosaïque virtuelle."""
    asset_list = [a.strip() for a in assets.split(",") if a.strip()] if assets else None
    return await services.mosaics.point_query(
        mosaic_id,
        lon,
        lat,
        assets=asset_list,
        credentials=credentials,
    )
