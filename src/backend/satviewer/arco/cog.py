"""Lecteur COG (Cloud Optimized GeoTIFF) avec overviews automatiques, expressions et MNT Terrarium."""

from __future__ import annotations

import hashlib
import json
import math
import threading
import time
from collections import OrderedDict
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from typing import Any

import morecantile
import numpy as np
from pyproj import Transformer
from rasterio.enums import Resampling
from rio_tiler.errors import TileOutsideBounds
from rio_tiler.io import Reader

from satviewer.arco.models import PointQueryResult, RasterMetadata, TileRenderParams, TileResult
from satviewer.arco.rendering import (
    encode_terrarium_png,
    evaluate_spectral_expression,
    render_array_to_image,
)
from satviewer.config import Settings
from satviewer.infra.cache import CacheStore
from satviewer.infra.telemetry import (
    record_render_duration,
    record_upstream_duration,
    set_cache_status,
    set_overview_level,
)
from satviewer.security.ssrf import UrlSecurityGuard

WEB_MERCATOR_TMS = morecantile.tms.get("WebMercatorQuad")


class ArcoReadError(RuntimeError):
    """Erreur métier lors de la lecture ou du rendu d'une donnée ARCO."""

    def __init__(self, message: str, *, code: str = "ARCO_READ_ERROR", status_code: int = 502) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def compute_safe_minzoom(
    bounds_wgs84: tuple[float, float, float, float],
    width: int,
    height: int,
    overviews: list[int],
    max_source_pixels_per_tile: int,
) -> int:
    """Calcule un niveau de zoom minimal protecteur pour éviter les lectures excessives sans overview."""
    coarsest_factor = max(overviews) if overviews else 1
    coarsest_pixels = max(1.0, (width / coarsest_factor) * (height / coarsest_factor))
    if coarsest_pixels <= max_source_pixels_per_tile:
        return 0

    lon_span = max(1e-4, abs(bounds_wgs84[2] - bounds_wgs84[0]))
    lat_span = max(1e-4, abs(bounds_wgs84[3] - bounds_wgs84[1]))
    # Nombre approximatif de tuiles nécessaires pour ramener la lecture sous le plafond
    ratio = math.sqrt(coarsest_pixels / max_source_pixels_per_tile)
    target_lon_per_tile = lon_span / max(1.0, ratio)
    target_lat_per_tile = lat_span / max(1.0, ratio)
    deg_span = min(target_lon_per_tile, target_lat_per_tile)
    zoom = int(math.ceil(math.log2(360.0 / max(1e-4, deg_span))))
    return max(0, min(18, zoom))


def select_overview_label(
    z: int,
    bounds_wgs84: tuple[float, float, float, float],
    width: int,
    overviews: list[int],
    tile_size: int = 256,
) -> str:
    """Estime le niveau d'overview interne sélectionné par GDAL/rio-tiler pour un zoom donné."""
    if not overviews:
        return "native"
    lon_span = max(1e-6, abs(bounds_wgs84[2] - bounds_wgs84[0]))
    native_deg_per_px = lon_span / max(1, width)
    tile_deg_per_px = (360.0 / (2**z)) / max(1, tile_size)
    ideal_decimation = tile_deg_per_px / native_deg_per_px
    if ideal_decimation < 1.5:
        return "native"
    eligible = [ov for ov in sorted(overviews) if ov <= ideal_decimation]
    chosen = eligible[-1] if eligible else min(overviews)
    return f"ovr-{chosen}x"


def _resampling_enum(name: str) -> Resampling:
    mapping = {
        "nearest": Resampling.nearest,
        "bilinear": Resampling.bilinear,
        "cubic": Resampling.cubic,
        "average": Resampling.average,
    }
    return mapping.get(name.lower(), Resampling.bilinear)


def _tile_cache_key(prefix: str, payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return f"{prefix}:{hashlib.sha256(raw).hexdigest()}"


class _ThreadLocalReaderCache:
    """Pool LRU par thread de lecteurs rio-tiler distants (réutilise IFD, blocs GDAL et keep-alive HTTP)."""

    def __init__(self, max_entries: int = 16) -> None:
        self._max_entries = max_entries
        self._local = threading.local()

    def _store(self) -> OrderedDict[str, Reader]:
        store: OrderedDict[str, Reader] | None = getattr(self._local, "readers", None)
        if store is None:
            store = OrderedDict()
            self._local.readers = store
        return store

    @contextmanager
    def acquire(self, safe_url: str) -> Iterator[Reader]:
        """Fournit un Reader réutilisé pour les URLs distantes, ou temporaire pour les fichiers locaux."""
        if not safe_url.startswith(("http://", "https://", "s3://")):
            with Reader(safe_url, tms=WEB_MERCATOR_TMS) as local_reader:
                yield local_reader
            return

        store = self._store()
        reader = store.get(safe_url)
        if reader is not None:
            store.move_to_end(safe_url)
        else:
            reader = Reader(safe_url, tms=WEB_MERCATOR_TMS)
            store[safe_url] = reader
            while len(store) > self._max_entries:
                _, evicted = store.popitem(last=False)
                with suppress(Exception):
                    evicted.close()

        try:
            yield reader
        except TileOutsideBounds:
            raise
        except Exception:
            # Évince le handle en cas d'erreur réseau ou d'expiration de token SAS
            broken = store.pop(safe_url, None)
            if broken is not None:
                with suppress(Exception):
                    broken.close()
            raise


class CogReader:
    """Lecteur COG modulaire avec overviews, multi-assets RGB/NDVI parallèles, point query et Terrarium DEM."""

    def __init__(
        self,
        *,
        cache: CacheStore,
        security_guard: UrlSecurityGuard,
        settings: Settings,
    ) -> None:
        self._cache = cache
        self._guard = security_guard
        self._settings = settings
        self._reader_pool = _ThreadLocalReaderCache(max_entries=16)
        self._band_executor = ThreadPoolExecutor(max_workers=16, thread_name_prefix="satviewer-cog")

    def inspect(self, source_url: str) -> RasterMetadata:
        """Inspecte les métadonnées, overviews et plage de zooms d'un COG distant ou local."""
        safe_url = self._guard.validate_remote_url(source_url)
        cache_key = f"cog:meta:{safe_url}"
        cached = self._cache.get(cache_key)
        if isinstance(cached, RasterMetadata):
            set_cache_status("HIT")
            return cached

        t0 = time.perf_counter()
        try:
            with self._reader_pool.acquire(safe_url) as src:
                dataset = src.dataset
                overviews = list(dataset.overviews(1)) if dataset.count >= 1 else []
                geo_bounds = src.get_geographic_bounds(WEB_MERCATOR_TMS.geographic_crs)
                bounds_wgs84 = (
                    float(geo_bounds[0]),
                    float(geo_bounds[1]),
                    float(geo_bounds[2]),
                    float(geo_bounds[3]),
                )
                safe_minzoom = compute_safe_minzoom(
                    bounds_wgs84,
                    dataset.width,
                    dataset.height,
                    overviews,
                    self._settings.max_source_pixels_per_tile,
                )
                src_minzoom = getattr(src, "minzoom", 0)
                src_maxzoom = getattr(src, "maxzoom", 18)
                minzoom = max(int(src_minzoom if src_minzoom is not None else 0), safe_minzoom)
                maxzoom = max(minzoom, int(src_maxzoom if src_maxzoom is not None else 18))

                dtype_str = str(dataset.dtypes[0]) if dataset.count >= 1 else "unknown"
                # Évite un téléchargement preview inutile sur les COG visuels uint8 (déjà en 0..255)
                recommended_rescale: tuple[float, float] | None = None
                if dtype_str != "uint8":
                    try:
                        preview = src.preview(max_size=128)
                        valid = preview.data[0][preview.mask.astype(bool)]
                        valid = valid[np.isfinite(valid)]
                        if valid.size > 0:
                            p2, p98 = np.percentile(valid, [2, 98])
                            recommended_rescale = (round(float(p2), 4), round(float(p98), 4))
                    except Exception:
                        recommended_rescale = None

                band_names = [
                    desc if desc else f"b{idx + 1}"
                    for idx, desc in enumerate(dataset.descriptions)
                ]
                meta = RasterMetadata(
                    source_url=source_url,
                    format="cog",
                    bounds_wgs84=bounds_wgs84,
                    crs=str(dataset.crs) if dataset.crs else "EPSG:4326",
                    width=int(dataset.width),
                    height=int(dataset.height),
                    bands=band_names,
                    dtype=dtype_str,
                    nodata=dataset.nodata,
                    overviews=overviews,
                    minzoom=minzoom,
                    maxzoom=maxzoom,
                    has_overviews=len(overviews) > 0,
                    recommended_rescale=recommended_rescale,
                )
        except Exception as exc:
            msg = str(exc)
            lowered = msg.lower()
            if (
                source_url.lower().endswith(".jp2")
                or "not recognized as being in a supported file format" in lowered
                or "403" in lowered
                or "accessdenied" in lowered
            ):
                raise ArcoReadError(
                    "Asset non supporté (ex. JPEG2000 .jp2) ou accès S3 Requester-Pays refusé. "
                    "Choisissez un asset COG public (ex. collection sentinel-2-l2a).",
                    code="UNSUPPORTED_OR_FORBIDDEN_ASSET",
                    status_code=400,
                ) from exc
            raise ArcoReadError(
                f"Impossible d'inspecter le COG : {exc}",
                code="COG_INSPECT_ERROR",
                status_code=502,
            ) from exc
        finally:
            record_upstream_duration((time.perf_counter() - t0) * 1000.0)

        set_cache_status("MISS")
        self._cache.set(cache_key, meta, ttl_seconds=self._settings.metadata_cache_ttl_seconds)
        return meta

    def read_raw_tile(
        self,
        source_url: str,
        z: int,
        x: int,
        y: int,
        *,
        bands: list[int] | None = None,
        tile_size: int = 256,
        resampling: str = "bilinear",
        nodata: float | None = None,
        buffer: int = 0,
    ) -> tuple[np.ndarray, np.ndarray, str] | None:
        """Lit les données brutes (C, H, W) et le masque booléen d'une tuile COG, ou None si hors emprise."""
        safe_url = self._guard.validate_remote_url(source_url)
        t0 = time.perf_counter()
        try:
            with self._reader_pool.acquire(safe_url) as src:
                dataset = src.dataset
                overviews = list(dataset.overviews(1)) if dataset.count >= 1 else []
                geo_bounds = src.get_geographic_bounds(WEB_MERCATOR_TMS.geographic_crs)
                ovr_label = select_overview_label(
                    z,
                    (
                        float(geo_bounds[0]),
                        float(geo_bounds[1]),
                        float(geo_bounds[2]),
                        float(geo_bounds[3]),
                    ),
                    dataset.width,
                    overviews,
                    tile_size=tile_size,
                )
                kwargs: dict[str, Any] = {
                    "tilesize": tile_size,
                    "resampling_method": resampling,
                    "buffer": buffer,
                }
                if bands:
                    kwargs["indexes"] = tuple(bands)
                if nodata is not None:
                    kwargs["nodata"] = nodata

                img = src.tile(x, y, z, **kwargs)
                data = np.asarray(img.data)
                mask = np.asarray(img.mask) > 0
                return data, mask, ovr_label
        except TileOutsideBounds:
            return None
        except Exception as exc:
            msg = str(exc)
            lowered = msg.lower()
            if (
                source_url.lower().endswith(".jp2")
                or "not recognized as being in a supported file format" in lowered
                or "403" in lowered
            ):
                raise ArcoReadError(
                    "Asset non-COG ou accès S3 Requester-Pays refusé.",
                    code="UNSUPPORTED_OR_FORBIDDEN_ASSET",
                    status_code=400,
                ) from exc
            raise ArcoReadError(
                f"Erreur lors de la lecture de la tuile COG ({z}/{x}/{y}) : {exc}",
                code="COG_TILE_ERROR",
                status_code=502,
            ) from exc
        finally:
            record_upstream_duration((time.perf_counter() - t0) * 1000.0)

    def read_tile(
        self,
        source_url: str,
        z: int,
        x: int,
        y: int,
        params: TileRenderParams,
        *,
        asset_urls: dict[str, str] | None = None,
    ) -> TileResult | None:
        """Génère une tuile PNG/WebP pour un COG unique ou une combinaison multi-assets (RGB/NDVI)."""
        tile_size = min(params.tile_size, self._settings.max_tile_size)
        cache_key = _tile_cache_key(
            "cog:tile",
            {
                "url": source_url,
                "asset_urls": asset_urls,
                "z": z,
                "x": x,
                "y": y,
                "params": params.model_dump(exclude_none=True),
            },
        )
        cached = self._cache.get(cache_key)
        if isinstance(cached, TileResult):
            set_cache_status("HIT")
            set_overview_level(cached.overview_level)
            return cached.model_copy(update={"cache_status": "HIT", "upstream_ms": 0.0})

        if asset_urls:
            # Lecture parallèle des bandes (ex. B04+B03+B11 ou Green+SWIR1 pour NDSI) -> gain ~3x
            items_list = list(asset_urls.items())
            if len(items_list) == 1:
                only_name, only_href = items_list[0]
                raw_results = [
                    (
                        only_name,
                        self.read_raw_tile(
                            only_href,
                            z,
                            x,
                            y,
                            bands=[1],
                            tile_size=tile_size,
                            resampling=params.resampling,
                            nodata=params.nodata,
                        ),
                    )
                ]
            else:
                futures = [
                    (
                        name,
                        self._band_executor.submit(
                            self.read_raw_tile,
                            href,
                            z,
                            x,
                            y,
                            bands=[1],
                            tile_size=tile_size,
                            resampling=params.resampling,
                            nodata=params.nodata,
                        ),
                    )
                    for name, href in items_list
                ]
                raw_results = [(name, fut.result()) for name, fut in futures]

            arrays: list[np.ndarray] = []
            named_vars: dict[str, np.ndarray] = {}
            combined_mask: np.ndarray | None = None
            ovr_label: str | None = None

            for asset_name, raw in raw_results:
                if raw is None:
                    return None
                arr, msk, ovr_label = raw
                band_2d = arr[0]
                arrays.append(band_2d)
                named_vars[asset_name] = band_2d
                named_vars[f"b{len(arrays)}"] = band_2d
                combined_mask = msk if combined_mask is None else (combined_mask & msk)

            assert combined_mask is not None
            t_render = time.perf_counter()
            if params.expression:
                expr_out = evaluate_spectral_expression(params.expression, named_vars)
                data_to_render = expr_out[np.newaxis, :, :]
            else:
                data_to_render = np.stack(arrays, axis=0)

            content, media_type = render_array_to_image(
                data_to_render,
                combined_mask,
                colormap=params.colormap,
                rescale=params.rescale,
                output_format=params.output_format,
            )
            record_render_duration((time.perf_counter() - t_render) * 1000.0)
        else:
            raw = self.read_raw_tile(
                source_url,
                z,
                x,
                y,
                bands=params.bands,
                tile_size=tile_size,
                resampling=params.resampling,
                nodata=params.nodata,
            )
            if raw is None:
                return None
            data, mask, ovr_label = raw

            t_render = time.perf_counter()
            if params.expression:
                named_vars = {f"b{i + 1}": data[i] for i in range(data.shape[0])}
                expr_out = evaluate_spectral_expression(params.expression, named_vars)
                data_to_render = expr_out[np.newaxis, :, :]
            else:
                data_to_render = data

            content, media_type = render_array_to_image(
                data_to_render,
                mask,
                colormap=params.colormap,
                rescale=params.rescale,
                output_format=params.output_format,
            )
            record_render_duration((time.perf_counter() - t_render) * 1000.0)

        result = TileResult(
            content=content,
            media_type=media_type,
            overview_level=ovr_label,
            cache_status="MISS",
        )
        set_cache_status("MISS")
        set_overview_level(ovr_label)
        self._cache.set(cache_key, result, ttl_seconds=self._settings.tile_cache_ttl_seconds)
        return result

    def read_dem_terrarium_tile(
        self,
        source_url: str,
        z: int,
        x: int,
        y: int,
        *,
        tile_size: int = 256,
    ) -> TileResult | None:
        """Génère une tuile d'élévation PNG encodée Terrarium pour le terrain 3D MapLibre."""
        safe_size = min(tile_size, self._settings.max_tile_size)
        cache_key = _tile_cache_key(
            "dem:terrarium",
            {"url": source_url, "z": z, "x": x, "y": y, "tile_size": safe_size},
        )
        cached = self._cache.get(cache_key)
        if isinstance(cached, TileResult):
            set_cache_status("HIT")
            set_overview_level(cached.overview_level)
            return cached.model_copy(update={"cache_status": "HIT", "upstream_ms": 0.0})

        # Lecture avec buffer=1 pour éviter les micro-coutures de maillage entre tuiles 3D voisines.
        raw = self.read_raw_tile(
            source_url,
            z,
            x,
            y,
            bands=[1],
            tile_size=safe_size,
            resampling="bilinear",
            buffer=1,
        )
        if raw is None:
            return None
        data, mask, ovr_label = raw
        if data.shape[-1] == safe_size + 2 and data.shape[-2] == safe_size + 2:
            data = data[:, 1:-1, 1:-1]
            mask = mask[1:-1, 1:-1]

        t_render = time.perf_counter()
        content, media_type = encode_terrarium_png(data[0], mask)
        record_render_duration((time.perf_counter() - t_render) * 1000.0)

        result = TileResult(
            content=content,
            media_type=media_type,
            overview_level=ovr_label,
            cache_status="MISS",
        )
        set_cache_status("MISS")
        set_overview_level(ovr_label)
        self._cache.set(cache_key, result, ttl_seconds=self._settings.tile_cache_ttl_seconds)
        return result

    def point_query(
        self,
        source_url: str,
        lon: float,
        lat: float,
        *,
        asset_urls: dict[str, str] | None = None,
    ) -> PointQueryResult:
        """Interroge les valeurs réelles (non quantifiées) au point géographique (lon, lat)."""
        values: dict[str, float | None] = {}
        t0 = time.perf_counter()
        try:
            if asset_urls:
                for name, href in asset_urls.items():
                    safe_url = self._guard.validate_remote_url(href)
                    with self._reader_pool.acquire(safe_url) as src:
                        pt = src.point(lon, lat)
                        val = float(pt.data[0])
                        values[name] = val if np.isfinite(val) and bool(pt.mask[0]) else None
            else:
                safe_url = self._guard.validate_remote_url(source_url)
                with self._reader_pool.acquire(safe_url) as src:
                    pt = src.point(lon, lat)
                    names = [
                        desc if desc else f"b{idx + 1}"
                        for idx, desc in enumerate(src.dataset.descriptions)
                    ]
                    for idx, val_raw in enumerate(pt.data):
                        val = float(val_raw)
                        valid = bool(pt.mask[idx]) if idx < len(pt.mask) else True
                        key = names[idx] if idx < len(names) else f"b{idx + 1}"
                        values[key] = val if (valid and np.isfinite(val)) else None
        except Exception as exc:
            raise ArcoReadError(
                f"Impossible d'interroger le point ({lon}, {lat}) : {exc}",
                code="COG_POINT_ERROR",
                status_code=400,
            ) from exc
        finally:
            record_upstream_duration((time.perf_counter() - t0) * 1000.0)

        return PointQueryResult(lon=lon, lat=lat, values=values, source_format="cog")


def transform_point_wgs84_to_crs(lon: float, lat: float, target_crs: str) -> tuple[float, float]:
    """Reprojette un point WGS84 (lon, lat) vers un CRS cible."""
    transformer = Transformer.from_crs("EPSG:4326", target_crs, always_xy=True)
    x, y = transformer.transform(lon, lat)
    return float(x), float(y)
