"""Routes HTTP pour le tuilage et l'inspection COG, Zarr/GeoZarr et MNT Terrarium 3D."""

from __future__ import annotations

import anyio
from fastapi import APIRouter, Depends, Query, Response

from satviewer.api.dependencies import AppServices, get_services, get_session_credentials
from satviewer.arco.models import (
    PointQueryResult,
    RasterMetadata,
    TileRenderParams,
    TileResult,
    ZarrTree,
)
from satviewer.security.credentials import SessionCredentials

router = APIRouter(prefix="/api/v1", tags=["ARCO Rasters & 3D DEM"])


def _parse_rescale(rescale: list[str] | None) -> list[tuple[float, float]] | None:
    if not rescale:
        return None
    parsed: list[tuple[float, float]] = []
    for raw in rescale:
        parts = raw.split(",")
        if len(parts) != 2:
            raise ValueError(f"Paramètre rescale invalide '{raw}' (attendu 'min,max').")
        parsed.append((float(parts[0]), float(parts[1])))
    return parsed


def _parse_dim_selection(sel: list[str] | None) -> dict[str, int | str]:
    result: dict[str, int | str] = {}
    for entry in sel or []:
        if ":" not in entry:
            continue
        k, v = entry.split(":", 1)
        result[k.strip()] = int(v) if v.strip().isdigit() else v.strip()
    return result


def _parse_named_assets(asset_pairs: list[str] | None) -> dict[str, str] | None:
    """Parse des paires `nom=https://...` pour les compositions multi-assets COG."""
    if not asset_pairs:
        return None
    mapping: dict[str, str] = {}
    for item in asset_pairs:
        if "=" not in item:
            raise ValueError("Format asset_url attendu : 'nom=https://...'.")
        key, href = item.split("=", 1)
        mapping[key.strip()] = href.strip()
    return mapping


@router.get("/cog/info", response_model=RasterMetadata)
async def cog_info(
    url: str = Query(...),
    catalog_id: str | None = Query(default=None),
    services: AppServices = Depends(get_services),
    credentials: SessionCredentials = Depends(get_session_credentials),
) -> RasterMetadata:
    """Inspecte un COG distant (CRS, emprise, overviews, minzoom/maxzoom, contraste conseillé)."""
    signed = await services.catalogs.sign_if_needed(
        url, catalog_id=catalog_id, credentials=credentials
    )
    return await anyio.to_thread.run_sync(services.cog_reader.inspect, signed)


@router.get("/cog/tiles/{z}/{x}/{y}.{ext}")
async def cog_tile(
    z: int,
    x: int,
    y: int,
    ext: str,
    url: str | None = Query(default=None),
    asset_url: list[str] | None = Query(default=None),
    catalog_id: str | None = Query(default=None),
    bands: str | None = Query(default=None),
    expression: str | None = Query(default=None),
    colormap: str | None = Query(default=None),
    rescale: list[str] | None = Query(default=None),
    resampling: str = Query(default="bilinear"),
    nodata: float | None = Query(default=None),
    tile_size: int = Query(default=256, ge=64, le=512),
    services: AppServices = Depends(get_services),
    credentials: SessionCredentials = Depends(get_session_credentials),
) -> Response:
    """Sert une tuile raster dynamique PNG/WebP pour un COG ou une combinaison multi-assets."""
    if not url and not asset_url:
        raise ValueError("Fournissez soit 'url', soit un ou plusieurs paramètres 'asset_url'.")

    named_assets = _parse_named_assets(asset_url)
    signed_assets: dict[str, str] | None = None
    if named_assets:
        signed_assets = {}
        for k, href in named_assets.items():
            signed_assets[k] = await services.catalogs.sign_if_needed(
                href, catalog_id=catalog_id, credentials=credentials
            )

    signed_url = (
        await services.catalogs.sign_if_needed(url, catalog_id=catalog_id, credentials=credentials)
        if url
        else ""
    )

    band_list = [int(b) for b in bands.split(",") if b.strip()] if bands else None
    params = TileRenderParams(
        bands=band_list,
        expression=expression,
        colormap=colormap,
        rescale=_parse_rescale(rescale),
        resampling=resampling,
        nodata=nodata,
        tile_size=tile_size,
        output_format="webp" if ext.lower() == "webp" else "png",
    )

    def _run() -> TileResult | None:
        return services.cog_reader.read_tile(
            signed_url, z, x, y, params, asset_urls=signed_assets
        )

    tile = await anyio.to_thread.run_sync(_run)
    if tile is None:
        return Response(status_code=204)

    return Response(
        content=tile.content,
        media_type=tile.media_type,
        headers={"Cache-Control": "public, max-age=600"},
    )


@router.get("/cog/point", response_model=PointQueryResult)
async def cog_point(
    lon: float = Query(...),
    lat: float = Query(...),
    url: str | None = Query(default=None),
    asset_url: list[str] | None = Query(default=None),
    catalog_id: str | None = Query(default=None),
    services: AppServices = Depends(get_services),
    credentials: SessionCredentials = Depends(get_session_credentials),
) -> PointQueryResult:
    """Interroge les valeurs réelles d'un COG (ou multi-assets) au point (lon, lat)."""
    named_assets = _parse_named_assets(asset_url)
    signed_assets: dict[str, str] | None = None
    if named_assets:
        signed_assets = {}
        for k, href in named_assets.items():
            signed_assets[k] = await services.catalogs.sign_if_needed(
                href, catalog_id=catalog_id, credentials=credentials
            )
    signed_url = (
        await services.catalogs.sign_if_needed(url, catalog_id=catalog_id, credentials=credentials)
        if url
        else ""
    )

    def _run() -> PointQueryResult:
        return services.cog_reader.point_query(signed_url, lon, lat, asset_urls=signed_assets)

    return await anyio.to_thread.run_sync(_run)


@router.get("/dem/tiles/{z}/{x}/{y}.png")
async def dem_terrarium_tile(
    z: int,
    x: int,
    y: int,
    url: str = Query(...),
    catalog_id: str | None = Query(default=None),
    tile_size: int = Query(default=256, ge=64, le=512),
    services: AppServices = Depends(get_services),
    credentials: SessionCredentials = Depends(get_session_credentials),
) -> Response:
    """Convertit un MNT COG en tuile PNG encodée Terrarium pour le relief 3D MapLibre."""
    signed_url = await services.catalogs.sign_if_needed(
        url, catalog_id=catalog_id, credentials=credentials
    )

    def _run() -> TileResult | None:
        return services.cog_reader.read_dem_terrarium_tile(
            signed_url, z, x, y, tile_size=tile_size
        )

    tile = await anyio.to_thread.run_sync(_run)
    if tile is None:
        return Response(status_code=204)

    return Response(
        content=tile.content,
        media_type=tile.media_type,
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.get("/zarr/tree", response_model=ZarrTree)
async def zarr_tree(
    url: str = Query(...),
    catalog_id: str | None = Query(default=None),
    services: AppServices = Depends(get_services),
    credentials: SessionCredentials = Depends(get_session_credentials),
) -> ZarrTree:
    """Inspecte la hiérarchie d'un store Zarr / GeoZarr / Copernicus EOPF."""
    signed_url = await services.catalogs.sign_if_needed(
        url, catalog_id=catalog_id, credentials=credentials
    )
    return await anyio.to_thread.run_sync(services.zarr_reader.inspect_tree, signed_url)


@router.get("/zarr/tiles/{z}/{x}/{y}.{ext}")
async def zarr_tile(
    z: int,
    x: int,
    y: int,
    ext: str,
    url: str = Query(...),
    variables: str = Query(..., description="Nom(s) de variable(s) séparés par virgule"),
    group: str = Query(default=""),
    catalog_id: str | None = Query(default=None),
    expression: str | None = Query(default=None),
    colormap: str | None = Query(default=None),
    rescale: list[str] | None = Query(default=None),
    resampling: str = Query(default="bilinear"),
    sel: list[str] | None = Query(default=None),
    tile_size: int = Query(default=256, ge=64, le=512),
    services: AppServices = Depends(get_services),
    credentials: SessionCredentials = Depends(get_session_credentials),
) -> Response:
    """Sert une tuile raster dynamique issue d'un store Zarr / GeoZarr avec overviews multi-échelles."""
    signed_url = await services.catalogs.sign_if_needed(
        url, catalog_id=catalog_id, credentials=credentials
    )
    var_list = [v.strip() for v in variables.split(",") if v.strip()]
    params = TileRenderParams(
        group=group,
        variables=var_list,
        expression=expression,
        colormap=colormap,
        rescale=_parse_rescale(rescale),
        resampling=resampling,
        dim_selection=_parse_dim_selection(sel),
        tile_size=tile_size,
        output_format="webp" if ext.lower() == "webp" else "png",
    )

    def _run() -> TileResult | None:
        return services.zarr_reader.read_tile(signed_url, z, x, y, params)

    tile = await anyio.to_thread.run_sync(_run)
    if tile is None:
        return Response(status_code=204)

    return Response(
        content=tile.content,
        media_type=tile.media_type,
        headers={"Cache-Control": "public, max-age=600"},
    )


@router.get("/zarr/point", response_model=PointQueryResult)
async def zarr_point(
    url: str = Query(...),
    lon: float = Query(...),
    lat: float = Query(...),
    variables: str = Query(...),
    group: str = Query(default=""),
    sel: list[str] | None = Query(default=None),
    catalog_id: str | None = Query(default=None),
    services: AppServices = Depends(get_services),
    credentials: SessionCredentials = Depends(get_session_credentials),
) -> PointQueryResult:
    """Interroge les valeurs réelles des variables Zarr/GeoZarr au point (lon, lat)."""
    signed_url = await services.catalogs.sign_if_needed(
        url, catalog_id=catalog_id, credentials=credentials
    )
    var_list = [v.strip() for v in variables.split(",") if v.strip()]
    dim_sel = _parse_dim_selection(sel)

    def _run() -> PointQueryResult:
        return services.zarr_reader.point_query(
            signed_url, lon, lat, group=group, variables=var_list, dim_selection=dim_sel
        )

    return await anyio.to_thread.run_sync(_run)
