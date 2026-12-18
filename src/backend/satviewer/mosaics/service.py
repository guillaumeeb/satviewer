"""Service de mosaïques virtuelles multi-produits avec filtrage spatial et priorité de recouvrement."""

from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import time
from typing import Literal

import anyio
import morecantile
import numpy as np
from pydantic import BaseModel, Field

from satviewer.arco.cog import ArcoReadError, CogReader
from satviewer.arco.models import PointQueryResult, TileRenderParams, TileResult
from satviewer.arco.rendering import evaluate_spectral_expression, render_array_to_image
from satviewer.catalogs.connectors import CatalogRegistry
from satviewer.config import Settings
from satviewer.infra.cache import CacheStore
from satviewer.infra.telemetry import (
    record_render_duration,
    set_cache_status,
    set_overview_level,
)
from satviewer.security.credentials import SessionCredentials

WEB_MERCATOR_TMS = morecantile.tms.get("WebMercatorQuad")
SortStrategy = Literal["date_desc", "cloud_asc", "selection_order"]

_BAND_ALIASES: dict[str, tuple[str, ...]] = {
    "blue": ("blue", "B02", "b02"),
    "green": ("green", "B03", "b03"),
    "red": ("red", "B04", "b04"),
    "nir": ("nir", "B08", "b08"),
    "swir16": ("swir16", "B11", "b11"),
    "swir22": ("swir22", "B12", "b12"),
    "visual": ("visual", "TCI", "tci"),
}


def _resolve_item_asset_href(assets_map: dict[str, str], requested_key: str) -> str | None:
    if requested_key in assets_map:
        return assets_map[requested_key]
    for alias in _BAND_ALIASES.get(requested_key.lower(), ()):
        if alias in assets_map:
            return assets_map[alias]
    return None


class MosaicItemInput(BaseModel):
    """Référence d'un item STAC participant à une mosaïque virtuelle."""

    id: str
    catalog_id: str | None = None
    bbox: tuple[float, float, float, float]
    datetime: str | None = None
    cloud_cover: float | None = None
    assets: dict[str, str]  # asset_key -> href


class MosaicCreateRequest(BaseModel):
    """Requête de création d'une mosaïque virtuelle à partir d'items adjacents."""

    name: str = "Mosaïque virtuelle"
    items: list[MosaicItemInput] = Field(min_length=1)
    sort_strategy: SortStrategy = "date_desc"
    default_assets: list[str] = Field(default_factory=lambda: ["visual"])


class MosaicDefinition(BaseModel):
    """Définition persistée temporairement en cache d'une mosaïque virtuelle."""

    mosaic_id: str
    name: str
    items: list[MosaicItemInput]
    sort_strategy: SortStrategy
    default_assets: list[str]
    bounds_wgs84: tuple[float, float, float, float]
    minzoom: int
    maxzoom: int
    item_count: int


def _bboxes_intersect(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> bool:
    return not (a[2] <= b[0] or a[0] >= b[2] or a[3] <= b[1] or a[1] >= b[3])


def _sort_items(items: list[MosaicItemInput], strategy: SortStrategy) -> list[MosaicItemInput]:
    if strategy == "selection_order":
        return list(items)
    if strategy == "cloud_asc":
        return sorted(
            items,
            key=lambda it: (
                it.cloud_cover if it.cloud_cover is not None else 101.0,
                -(hash(it.datetime) if it.datetime is None else 0),
            ),
        )
    # Par défaut : date_desc (item le plus récent en priorité)
    return sorted(items, key=lambda it: it.datetime or "", reverse=True)


class MosaicService:
    """Gère le registre des mosaïques virtuelles et la fusion progressive des pixels valides."""

    def __init__(
        self,
        *,
        cache: CacheStore,
        cog_reader: CogReader,
        catalog_registry: CatalogRegistry,
        settings: Settings,
    ) -> None:
        self._cache = cache
        self._cog_reader = cog_reader
        self._catalogs = catalog_registry
        self._settings = settings

    def create_mosaic(self, request: MosaicCreateRequest) -> MosaicDefinition:
        """Enregistre une nouvelle mosaïque virtuelle triée et calcule son emprise globale."""
        if len(request.items) > self._settings.max_items_per_mosaic:
            raise ArcoReadError(
                f"Trop d'items pour une mosaïque (max {self._settings.max_items_per_mosaic}).",
                code="MOSAIC_TOO_MANY_ITEMS",
                status_code=400,
            )

        ordered = _sort_items(request.items, request.sort_strategy)
        minx = min(it.bbox[0] for it in ordered)
        miny = min(it.bbox[1] for it in ordered)
        maxx = max(it.bbox[2] for it in ordered)
        maxy = max(it.bbox[3] for it in ordered)

        mosaic_id = secrets.token_hex(8)
        definition = MosaicDefinition(
            mosaic_id=mosaic_id,
            name=request.name,
            items=ordered,
            sort_strategy=request.sort_strategy,
            default_assets=request.default_assets,
            bounds_wgs84=(minx, miny, maxx, maxy),
            minzoom=3,
            maxzoom=16,
            item_count=len(ordered),
        )
        self._cache.set(
            self._key(mosaic_id),
            definition,
            ttl_seconds=self._settings.mosaic_ttl_seconds,
        )
        return definition

    def get_mosaic(self, mosaic_id: str) -> MosaicDefinition:
        """Récupère une définition de mosaïque existante ou lève une erreur 404."""
        found = self._cache.get(self._key(mosaic_id))
        if not isinstance(found, MosaicDefinition):
            raise ArcoReadError(
                f"Mosaïque '{mosaic_id}' introuvable ou expirée.",
                code="MOSAIC_NOT_FOUND",
                status_code=404,
            )
        return found

    async def read_tile(
        self,
        mosaic_id: str,
        z: int,
        x: int,
        y: int,
        params: TileRenderParams,
        *,
        sort_strategy: SortStrategy | None = None,
        credentials: SessionCredentials | None = None,
    ) -> TileResult | None:
        """Compose une tuile de mosaïque en ne lisant que les items intersectant la tuile."""
        definition = self.get_mosaic(mosaic_id)
        effective_strategy = sort_strategy or definition.sort_strategy
        assets = params.assets or definition.default_assets
        tile_size = min(params.tile_size, self._settings.max_tile_size)

        cache_payload = {
            "mosaic_id": mosaic_id,
            "z": z,
            "x": x,
            "y": y,
            "assets": assets,
            "strategy": effective_strategy,
            "params": params.model_dump(exclude_none=True),
        }
        tile_cache_key = f"mosaic:tile:{hashlib.sha256(json.dumps(cache_payload, sort_keys=True, default=str).encode()).hexdigest()}"
        cached = self._cache.get(tile_cache_key)
        if isinstance(cached, TileResult):
            set_cache_status("HIT")
            set_overview_level(cached.overview_level)
            return cached.model_copy(update={"cache_status": "HIT", "upstream_ms": 0.0})

        tile_bounds = WEB_MERCATOR_TMS.bounds(morecantile.Tile(x=x, y=y, z=z))
        tile_bbox = (tile_bounds.left, tile_bounds.bottom, tile_bounds.right, tile_bounds.top)

        ordered_items = _sort_items(definition.items, effective_strategy)
        intersecting = [it for it in ordered_items if _bboxes_intersect(it.bbox, tile_bbox)]
        if not intersecting:
            return None

        # Garde-fou anti-explosion sur le nombre d'assets lus par tuile
        candidates = intersecting[: self._settings.max_assets_per_tile]

        # Lecture parallèle par lots (évite de bloquer la boucle asyncio et parallélise les coutures)
        composite_data: np.ndarray | None = None
        composite_mask: np.ndarray | None = None
        overview_used: str | None = None
        batch_size = 3

        for start_idx in range(0, len(candidates), batch_size):
            if composite_mask is not None and bool(np.all(composite_mask)):
                break
            batch = candidates[start_idx : start_idx + batch_size]
            batch_results = await asyncio.gather(
                *[
                    self._read_item_tile(
                        item,
                        assets,
                        z,
                        x,
                        y,
                        tile_size=tile_size,
                        params=params,
                        credentials=credentials,
                    )
                    for item in batch
                ]
            )
            for item_data, item_mask, ovr in batch_results:
                if item_data is None or item_mask is None:
                    continue
                overview_used = overview_used or ovr
                if composite_data is None or composite_mask is None:
                    composite_data = item_data.astype(np.float32, copy=True)
                    composite_mask = item_mask.astype(bool, copy=True)
                else:
                    # FirstMethod : remplit uniquement les pixels encore nodata
                    fill_here = (~composite_mask) & item_mask
                    if np.any(fill_here):
                        for c_idx in range(min(composite_data.shape[0], item_data.shape[0])):
                            composite_data[c_idx][fill_here] = item_data[c_idx][fill_here]
                        composite_mask |= fill_here
                if bool(np.all(composite_mask)):
                    break

        if composite_data is None or composite_mask is None or not np.any(composite_mask):
            return None

        t_render = time.perf_counter()
        content, media_type = render_array_to_image(
            composite_data,
            composite_mask,
            colormap=params.colormap,
            rescale=params.rescale,
            output_format=params.output_format,
        )
        record_render_duration((time.perf_counter() - t_render) * 1000.0)

        result = TileResult(
            content=content,
            media_type=media_type,
            overview_level=overview_used,
            cache_status="MISS",
        )
        set_cache_status("MISS")
        set_overview_level(overview_used)
        self._cache.set(tile_cache_key, result, ttl_seconds=self._settings.tile_cache_ttl_seconds)
        return result

    async def _read_item_tile(
        self,
        item: MosaicItemInput,
        assets: list[str],
        z: int,
        x: int,
        y: int,
        *,
        tile_size: int,
        params: TileRenderParams,
        credentials: SessionCredentials | None,
    ) -> tuple[np.ndarray | None, np.ndarray | None, str | None]:
        if len(assets) == 1 and not params.expression:
            href = _resolve_item_asset_href(item.assets, assets[0])
            if not href:
                return None, None, None
            signed = await self._catalogs.sign_if_needed(
                href, catalog_id=item.catalog_id, credentials=credentials
            )
            raw = await anyio.to_thread.run_sync(
                lambda: self._cog_reader.read_raw_tile(
                    signed,
                    z,
                    x,
                    y,
                    tile_size=tile_size,
                    resampling=params.resampling,
                    nodata=params.nodata,
                )
            )
            if raw is None:
                return None, None, None
            return raw[0], raw[1], raw[2]

        signed_pairs: list[tuple[str, str]] = []
        for asset_key in assets:
            href = _resolve_item_asset_href(item.assets, asset_key)
            if not href:
                return None, None, None
            signed = await self._catalogs.sign_if_needed(
                href, catalog_id=item.catalog_id, credentials=credentials
            )
            signed_pairs.append((asset_key, signed))

        # Lecture parallèle de toutes les bandes de l'item dans le pool de threads
        async def _read_band(signed_href: str) -> tuple[np.ndarray, np.ndarray, str] | None:
            return await anyio.to_thread.run_sync(
                lambda: self._cog_reader.read_raw_tile(
                    signed_href,
                    z,
                    x,
                    y,
                    bands=[1],
                    tile_size=tile_size,
                    resampling=params.resampling,
                    nodata=params.nodata,
                )
            )

        raw_bands = await asyncio.gather(*[_read_band(sh) for _, sh in signed_pairs])

        bands_arrays: list[np.ndarray] = []
        named_vars: dict[str, np.ndarray] = {}
        combined_mask: np.ndarray | None = None
        ovr_label: str | None = None

        for (asset_key, _), raw in zip(signed_pairs, raw_bands, strict=True):
            if raw is None:
                return None, None, None
            arr, msk, ovr_label = raw
            bands_arrays.append(arr[0])
            named_vars[asset_key] = arr[0]
            named_vars[f"b{len(bands_arrays)}"] = arr[0]
            combined_mask = msk if combined_mask is None else (combined_mask & msk)

        if not bands_arrays or combined_mask is None:
            return None, None, None

        if params.expression:
            expr_out = evaluate_spectral_expression(params.expression, named_vars)
            return expr_out[np.newaxis, :, :], combined_mask, ovr_label
        return np.stack(bands_arrays, axis=0), combined_mask, ovr_label

    async def point_query(
        self,
        mosaic_id: str,
        lon: float,
        lat: float,
        *,
        assets: list[str] | None = None,
        credentials: SessionCredentials | None = None,
    ) -> PointQueryResult:
        """Retourne la valeur du premier item valide de la mosaïque couvrant le point (lon, lat)."""
        definition = self.get_mosaic(mosaic_id)
        chosen_assets = assets or definition.default_assets
        point_box = (lon, lat, lon + 1e-9, lat + 1e-9)

        for item in definition.items:
            if not _bboxes_intersect(item.bbox, point_box):
                continue
            signed_map: dict[str, str] = {}
            for key in chosen_assets:
                href = _resolve_item_asset_href(item.assets, key)
                if href:
                    signed_map[key] = await self._catalogs.sign_if_needed(
                        href, catalog_id=item.catalog_id, credentials=credentials
                    )
            if not signed_map:
                continue
            if len(signed_map) == 1:
                only_href = next(iter(signed_map.values()))
                res = self._cog_reader.point_query(only_href, lon, lat)
            else:
                res = self._cog_reader.point_query("", lon, lat, asset_urls=signed_map)
            if any(v is not None for v in res.values.values()):
                return PointQueryResult(
                    lon=lon,
                    lat=lat,
                    values=res.values,
                    source_format="mosaic",
                )

        return PointQueryResult(lon=lon, lat=lat, values={}, source_format="mosaic")

    @staticmethod
    def _key(mosaic_id: str) -> str:
        return f"mosaic:def:{mosaic_id}"
