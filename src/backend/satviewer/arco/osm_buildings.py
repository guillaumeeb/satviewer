"""Service d'accès aux bâtiments OSM / Overture Maps au format GeoParquet 1.1 via catalogue STAC."""

from __future__ import annotations

import io
import time
from typing import Any

import httpx
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.ipc as pa_ipc
from pydantic import BaseModel, Field

from satviewer.arco.cog import ArcoReadError
from satviewer.arco.geoparquet import GeoParquetReader
from satviewer.config import Settings
from satviewer.infra.cache import CacheStore
from satviewer.infra.telemetry import record_upstream_duration, set_cache_status

OVERTURE_STAC_ROOT = "https://stac.overturemaps.org/catalog.json"
MAX_OSM_BBOX_SPAN_DEG = 1.0
DEFAULT_BUILDING_COLUMNS = ["id", "height", "num_floors", "class", "subtype"]


class OsmBuildingsPartition(BaseModel):
    """Partition GeoParquet Overture Maps / OSM couvrant une zone géographique."""

    item_id: str
    bbox: tuple[float, float, float, float]
    parquet_url: str


class OsmBuildingsInfo(BaseModel):
    """Résumé des partitions GeoParquet OSM/Overture intersectant une emprise."""

    release: str
    bbox: tuple[float, float, float, float]
    partitions: list[OsmBuildingsPartition] = Field(default_factory=list)
    columns: list[str] = Field(default_factory=lambda: list(DEFAULT_BUILDING_COLUMNS))


def _bboxes_intersect(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> bool:
    return not (a[2] <= b[0] or a[0] >= b[2] or a[3] <= b[1] or a[1] >= b[3])


class OsmBuildingsService:
    """Résout les partitions GeoParquet Overture/OSM par emprise et les streame en GeoArrow IPC."""

    def __init__(
        self,
        *,
        cache: CacheStore,
        geoparquet_reader: GeoParquetReader,
        settings: Settings,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._cache = cache
        self._reader = geoparquet_reader
        self._settings = settings
        self._external_client = http_client

    def _get_json(self, url: str) -> dict[str, Any]:
        t0 = time.perf_counter()
        try:
            if self._external_client is not None:
                resp = self._external_client.get(url)
            else:
                with httpx.Client(timeout=self._settings.http_timeout_seconds, follow_redirects=True) as client:
                    resp = client.get(url)
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict):
                raise ValueError("Réponse JSON Overture STAC invalide.")
            return data
        except Exception as exc:
            raise ArcoReadError(
                f"Impossible d'interroger le catalogue Overture OSM Buildings : {exc}",
                code="OSM_BUILDINGS_STAC_ERROR",
                status_code=502,
            ) from exc
        finally:
            record_upstream_duration((time.perf_counter() - t0) * 1000.0)

    def _load_collection_index(self) -> tuple[str, list[tuple[tuple[float, float, float, float], str]]]:
        """Charge (avec cache 1h) la dernière release Overture et les 512 emprises de partitions."""
        cache_key = "overture:buildings:index"
        cached = self._cache.get(cache_key)
        if isinstance(cached, tuple):
            return cached

        root = self._get_json(OVERTURE_STAC_ROOT)
        release = str(root.get("latest") or "").strip()
        if not release:
            raise ArcoReadError(
                "Impossible de déterminer la dernière release Overture Maps.",
                code="OSM_BUILDINGS_NO_RELEASE",
                status_code=502,
            )

        col_url = f"https://stac.overturemaps.org/{release}/buildings/building/collection.json"
        col = self._get_json(col_url)
        raw_bboxes = ((col.get("extent") or {}).get("spatial") or {}).get("bbox") or []
        item_links = [
            str(link["href"])
            for link in (col.get("links") or [])
            if isinstance(link, dict) and link.get("rel") == "item" and link.get("href")
        ]

        # raw_bboxes[0] est l'union globale, raw_bboxes[1..N] correspondent aux N items de partition
        offset = 1 if len(raw_bboxes) == len(item_links) + 1 else 0
        entries: list[tuple[tuple[float, float, float, float], str]] = []
        for idx, href in enumerate(item_links):
            if idx + offset >= len(raw_bboxes):
                break
            b = raw_bboxes[idx + offset]
            if isinstance(b, list) and len(b) >= 4:
                entries.append(((float(b[0]), float(b[1]), float(b[2]), float(b[3])), href))

        result = (release, entries)
        self._cache.set(cache_key, result, ttl_seconds=3600)
        return result

    def _resolve_item_parquet_url(self, item_href: str) -> tuple[str, str]:
        """Récupère l'URL HTTPS Azure (ou AWS en repli) d'une partition GeoParquet Overture."""
        cache_key = f"overture:item:{item_href}"
        cached = self._cache.get(cache_key)
        if isinstance(cached, tuple):
            return cached

        item = self._get_json(item_href)
        assets = item.get("assets") or {}
        # Azure Blob HTTPS fonctionne nativement en HTTP Range 206 y compris derrière les proxies d'entreprise
        parquet_url = (
            (assets.get("azure") or {}).get("href")
            or (assets.get("aws") or {}).get("href")
        )
        if not parquet_url:
            raise ArcoReadError(
                f"Aucun asset GeoParquet trouvé dans la partition Overture '{item_href}'.",
                code="OSM_BUILDINGS_NO_ASSET",
                status_code=502,
            )
        pair = (str(item.get("id") or item_href.rsplit("/", 1)[-1]), str(parquet_url))
        self._cache.set(cache_key, pair, ttl_seconds=3600)
        return pair

    def resolve_partitions(self, bbox: tuple[float, float, float, float]) -> OsmBuildingsInfo:
        """Retourne les partitions GeoParquet Overture/OSM couvrant la bbox demandée."""
        lon_span = abs(bbox[2] - bbox[0])
        lat_span = abs(bbox[3] - bbox[1])
        if lon_span > MAX_OSM_BBOX_SPAN_DEG or lat_span > MAX_OSM_BBOX_SPAN_DEG:
            raise ArcoReadError(
                f"Zone trop vaste ({lon_span:.2f}° x {lat_span:.2f}°). "
                f"Zoomez davantage (zoom >= 13, emprise <= {MAX_OSM_BBOX_SPAN_DEG}°) pour charger les bâtiments OSM.",
                code="OSM_BBOX_TOO_LARGE",
                status_code=400,
            )

        release, entries = self._load_collection_index()
        partitions: list[OsmBuildingsPartition] = []
        for part_bbox, item_href in entries:
            if _bboxes_intersect(part_bbox, bbox):
                item_id, parquet_url = self._resolve_item_parquet_url(item_href)
                partitions.append(
                    OsmBuildingsPartition(
                        item_id=item_id,
                        bbox=part_bbox,
                        parquet_url=parquet_url,
                    )
                )
                # Garde-fou : au plus 3 partitions simultanées
                if len(partitions) >= 3:
                    break

        return OsmBuildingsInfo(release=release, bbox=bbox, partitions=partitions)

    def query_geoarrow(
        self,
        bbox: tuple[float, float, float, float],
        *,
        limit: int = 3000,
        min_height: float | None = None,
    ) -> tuple[bytes, int, OsmBuildingsInfo]:
        """Extrait les bâtiments OSM/Overture sur la bbox en flux binaire GeoArrow IPC."""
        info = self.resolve_partitions(bbox)
        capped_limit = min(max(1, limit), self._settings.max_vector_features)

        tables: list[pa.Table] = []
        remaining = capped_limit
        for part in info.partitions:
            if remaining <= 0:
                break
            tbl = self._reader.read_geoarrow_table(
                part.parquet_url,
                bbox=bbox,
                columns=DEFAULT_BUILDING_COLUMNS,
                limit=remaining,
            )
            if min_height is not None and "height" in tbl.column_names and tbl.num_rows > 0:
                mask = pc.greater_equal(tbl["height"], min_height)
                tbl = tbl.filter(pc.fill_null(mask, False))
            if tbl.num_rows > 0:
                tables.append(tbl)
                remaining -= tbl.num_rows

        if tables:
            combined = pa.concat_tables(tables, promote_options="default") if len(tables) > 1 else tables[0]
        else:
            geom_field = pa.field(
                "geometry",
                pa.binary(),
                metadata={
                    b"ARROW:extension:name": b"geoarrow.wkb",
                    b"ARROW:extension:metadata": b'{"crs": "EPSG:4326"}',
                },
            )
            empty_schema = pa.schema(
                [
                    geom_field,
                    pa.field("id", pa.string()),
                    pa.field("height", pa.float64()),
                    pa.field("num_floors", pa.int32()),
                    pa.field("class", pa.string()),
                    pa.field("subtype", pa.string()),
                ]
            )
            combined = pa.Table.from_arrays([pa.array([], type=f.type) for f in empty_schema], schema=empty_schema)

        sink = io.BytesIO()
        with pa_ipc.new_stream(sink, combined.schema) as writer:
            writer.write_table(combined)
        set_cache_status("BYPASS")
        return sink.getvalue(), combined.num_rows, info
