"""Lecteur GeoParquet -> GeoArrow IPC (compatible deck.gl et notebooks lonboard)."""

from __future__ import annotations

import io
import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import fsspec
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.ipc as pa_ipc
import pyarrow.parquet as pq
from pyproj import CRS, Transformer
from shapely import from_wkb, to_wkb
from shapely.geometry import box
from shapely.ops import transform as shapely_transform

from satviewer.arco.cog import ArcoReadError
from satviewer.arco.models import VectorColumnSchema, VectorMetadata
from satviewer.config import Settings
from satviewer.infra.cache import CacheStore
from satviewer.infra.telemetry import (
    record_render_duration,
    record_upstream_duration,
    set_cache_status,
)
from satviewer.security.ssrf import UrlSecurityGuard


@contextmanager
def _open_parquet_file(source_url: str) -> Iterator[pq.ParquetFile]:
    """Ouvre un fichier GeoParquet distant (HTTP/S3 via fsspec) ou local en gestionnaire de contexte."""
    if source_url.startswith(("http://", "https://", "s3://")):
        fs, path = fsspec.core.url_to_fs(source_url)
        with fs.open(path, "rb") as handle:
            yield pq.ParquetFile(handle)
    else:
        with open(source_url, "rb") as handle:
            yield pq.ParquetFile(handle)


def _parse_geo_metadata(schema: pa.Schema) -> tuple[str, dict[str, Any]]:
    """Extrait la colonne géométrique principale et ses métadonnées GeoParquet v1.0/v1.1."""
    raw_meta = schema.metadata or {}
    geo_bytes = raw_meta.get(b"geo")
    if geo_bytes:
        geo_json = json.loads(geo_bytes.decode("utf-8"))
        primary = str(geo_json.get("primary_column", "geometry"))
        col_meta = (geo_json.get("columns") or {}).get(primary) or {}
        return primary, col_meta

    for candidate in ("geometry", "geom", "wkb_geometry"):
        if candidate in schema.names:
            return candidate, {}
    raise ArcoReadError(
        "Aucune colonne géométrique GeoParquet détectée dans ce fichier.",
        code="GEOPARQUET_NO_GEOMETRY",
        status_code=400,
    )


def _extract_crs_string(col_meta: dict[str, Any]) -> str:
    crs_val = col_meta.get("crs")
    if not crs_val:
        return "EPSG:4326"
    try:
        parsed = CRS.from_user_input(crs_val)
        epsg = parsed.to_epsg()
        return f"EPSG:{epsg}" if epsg else parsed.to_string()
    except Exception:
        return "EPSG:4326"


def _row_group_intersects_bbox(
    rg_meta: Any,
    bbox_col_idx_map: dict[str, int],
    query_bbox: tuple[float, float, float, float],
) -> bool:
    """Effectue le pruning spatial d'un row-group via les statistiques min/max GeoParquet 1.1."""
    if not bbox_col_idx_map:
        return True
    q_minx, q_miny, q_maxx, q_maxy = query_bbox
    try:
        xmin_stats = rg_meta.column(bbox_col_idx_map["xmin"]).statistics
        xmax_stats = rg_meta.column(bbox_col_idx_map["xmax"]).statistics
        ymin_stats = rg_meta.column(bbox_col_idx_map["ymin"]).statistics
        ymax_stats = rg_meta.column(bbox_col_idx_map["ymax"]).statistics
        if not (xmin_stats and xmax_stats and ymin_stats and ymax_stats):
            return True
        if xmax_stats.max < q_minx or xmin_stats.min > q_maxx:
            return False
        if ymax_stats.max < q_miny or ymin_stats.min > q_maxy:
            return False
    except Exception:
        return True
    return True


def _find_bbox_struct_column_indices(pf: pq.ParquetFile) -> dict[str, int]:
    """Repère les feuilles bbox.xmin/ymin/xmax/ymax d'un fichier GeoParquet 1.1 pour le pruning."""
    schema = pf.schema
    found: dict[str, int] = {}
    for idx in range(len(schema)):
        col_path = schema.column(idx).path
        parts = col_path.split(".")
        if len(parts) == 2 and parts[0] == "bbox" and parts[1] in {"xmin", "ymin", "xmax", "ymax"}:
            found[parts[1]] = idx
    return found if len(found) == 4 else {}


class GeoParquetReader:
    """Lecteur GeoParquet optimisé (pruning spatial, projection de colonnes, sortie GeoArrow IPC)."""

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

    def inspect(self, source_url: str) -> VectorMetadata:
        """Inspecte le schéma, le CRS, l'emprise et un échantillon d'attributs d'un GeoParquet."""
        safe_url = self._guard.validate_remote_url(source_url)
        cache_key = f"geoparquet:meta:{safe_url}"
        cached = self._cache.get(cache_key)
        if isinstance(cached, VectorMetadata):
            set_cache_status("HIT")
            return cached

        t0 = time.perf_counter()
        try:
            with _open_parquet_file(safe_url) as pf:
                arrow_schema = pf.schema_arrow
                geom_col, col_meta = _parse_geo_metadata(arrow_schema)
                crs_str = _extract_crs_string(col_meta)

                bbox_raw = col_meta.get("bbox")
                bounds_wgs84: tuple[float, float, float, float] | None = None
                if isinstance(bbox_raw, list) and len(bbox_raw) >= 4:
                    bounds_wgs84 = (
                        float(bbox_raw[0]),
                        float(bbox_raw[1]),
                        float(bbox_raw[2]),
                        float(bbox_raw[3]),
                    )

                has_bbox_col = bool(_find_bbox_struct_column_indices(pf))
                geom_types = [str(gt) for gt in (col_meta.get("geometry_types") or [])]

                # Échantillon léger du premier row-group (hors géométrie) pour statistiques de symbologie
                attr_cols = [
                    f.name
                    for f in arrow_schema
                    if f.name != geom_col and f.name != "bbox" and not pa.types.is_nested(f.type)
                ]
                sample_table = (
                    pf.read_row_group(0, columns=attr_cols).slice(0, 200)
                    if pf.num_row_groups > 0 and attr_cols
                    else None
                )

                columns_schema: list[VectorColumnSchema] = []
                for field in arrow_schema:
                    if field.name in {geom_col, "bbox"}:
                        continue
                    is_num = bool(pa.types.is_integer(field.type) or pa.types.is_floating(field.type))
                    sample_min: float | None = None
                    sample_max: float | None = None
                    sample_values: list[Any] = []
                    if sample_table is not None and field.name in sample_table.column_names:
                        col_py = [v for v in sample_table[field.name].to_pylist() if v is not None]
                        if is_num and col_py:
                            sample_min = float(min(col_py))
                            sample_max = float(max(col_py))
                        elif col_py:
                            seen: list[Any] = []
                            for val in col_py:
                                if val not in seen:
                                    seen.append(val)
                                if len(seen) >= 8:
                                    break
                            sample_values = seen

                    columns_schema.append(
                        VectorColumnSchema(
                            name=field.name,
                            arrow_type=str(field.type),
                            is_numeric=is_num,
                            sample_min=sample_min,
                            sample_max=sample_max,
                            sample_values=sample_values,
                        )
                    )

                meta = VectorMetadata(
                    source_url=source_url,
                    geometry_column=geom_col,
                    geometry_types=geom_types,
                    crs=crs_str,
                    bounds_wgs84=bounds_wgs84,
                    num_rows=int(pf.metadata.num_rows),
                    num_row_groups=int(pf.num_row_groups),
                    has_bbox_column=has_bbox_col,
                    columns=columns_schema,
                )
        except ArcoReadError:
            raise
        except Exception as exc:
            raise ArcoReadError(
                f"Impossible d'inspecter le fichier GeoParquet : {exc}",
                code="GEOPARQUET_INSPECT_ERROR",
                status_code=502,
            ) from exc
        finally:
            record_upstream_duration((time.perf_counter() - t0) * 1000.0)

        set_cache_status("MISS")
        self._cache.set(cache_key, meta, ttl_seconds=self._settings.metadata_cache_ttl_seconds)
        return meta

    def read_geoarrow_table(
        self,
        source_url: str,
        *,
        bbox: tuple[float, float, float, float] | None = None,
        columns: list[str] | None = None,
        limit: int | None = None,
    ) -> pa.Table:
        """Lit un sous-ensemble GeoParquet et retourne une table PyArrow GeoArrow (WKB EPSG:4326).

        Cette méthode est volontairement indépendante de FastAPI pour être réutilisable directement
        avec ``lonboard`` dans un notebook Python (EX-NF-03).
        """
        safe_url = self._guard.validate_remote_url(source_url)
        max_rows = min(limit or self._settings.max_vector_features, self._settings.max_vector_features)

        t0 = time.perf_counter()
        try:
            with _open_parquet_file(safe_url) as pf:
                arrow_schema = pf.schema_arrow
                geom_col, col_meta = _parse_geo_metadata(arrow_schema)
                crs_str = _extract_crs_string(col_meta)
                src_crs = CRS.from_user_input(crs_str)
                needs_reproject = src_crs.to_epsg() != 4326
                transformer = (
                    Transformer.from_crs(src_crs, "EPSG:4326", always_xy=True)
                    if needs_reproject
                    else None
                )

                # Projection de colonnes stricte
                if columns:
                    selected_attrs = [c for c in columns if c in arrow_schema.names and c != geom_col]
                else:
                    selected_attrs = [
                        f.name
                        for f in arrow_schema
                        if f.name != geom_col and f.name != "bbox" and not pa.types.is_nested(f.type)
                    ][:12]
                cols_to_read = [geom_col, *selected_attrs]
                has_bbox_struct = bool(_find_bbox_struct_column_indices(pf))
                read_bbox_for_filter = (
                    bbox is not None
                    and not needs_reproject
                    and has_bbox_struct
                    and "bbox" in arrow_schema.names
                )
                if read_bbox_for_filter and "bbox" not in cols_to_read:
                    cols_to_read.append("bbox")

                bbox_indices = _find_bbox_struct_column_indices(pf)
                rg_indices = [
                    i
                    for i in range(pf.num_row_groups)
                    if bbox is None
                    or needs_reproject
                    or _row_group_intersects_bbox(pf.metadata.row_group(i), bbox_indices, bbox)
                ]

                # Trie les row-groups du plus proche du centre de la bbox vers l'extérieur
                # pour garantir que les entités au centre de l'écran soient chargées en priorité sous `limit`.
                if bbox is not None and bbox_indices and len(rg_indices) > 1:
                    qcx = (bbox[0] + bbox[2]) / 2.0
                    qcy = (bbox[1] + bbox[3]) / 2.0

                    def _rg_center_dist(rg_i: int) -> float:
                        rg_m = pf.metadata.row_group(rg_i)
                        try:
                            sx0 = rg_m.column(bbox_indices["xmin"]).statistics.min
                            sx1 = rg_m.column(bbox_indices["xmax"]).statistics.max
                            sy0 = rg_m.column(bbox_indices["ymin"]).statistics.min
                            sy1 = rg_m.column(bbox_indices["ymax"]).statistics.max
                            cx = (float(sx0) + float(sx1)) / 2.0
                            cy = (float(sy0) + float(sy1)) / 2.0
                            return (cx - qcx) ** 2 + (cy - qcy) ** 2
                        except Exception:
                            return float("inf")

                    rg_indices.sort(key=_rg_center_dist)

                # Voie rapide C++ PyArrow (sans boucle Python Shapely) lorsque le fichier est déjà
                # en EPSG:4326 et dispose de la colonne struct `bbox` GeoParquet 1.1.
                if read_bbox_for_filter and bbox is not None:
                    q_minx, q_miny, q_maxx, q_maxy = bbox
                    fast_tables: list[pa.Table] = []
                    collected = 0
                    for rg_idx in rg_indices:
                        if collected >= max_rows:
                            break
                        rg_table = pf.read_row_group(rg_idx, columns=cols_to_read)
                        bbox_col = rg_table["bbox"]
                        mask_x = pc.and_(
                            pc.greater_equal(pc.struct_field(bbox_col, "xmax"), q_minx),
                            pc.less_equal(pc.struct_field(bbox_col, "xmin"), q_maxx),
                        )
                        mask_y = pc.and_(
                            pc.greater_equal(pc.struct_field(bbox_col, "ymax"), q_miny),
                            pc.less_equal(pc.struct_field(bbox_col, "ymin"), q_maxy),
                        )
                        valid_geom = pc.is_valid(rg_table[geom_col])
                        filtered = rg_table.filter(pc.and_(pc.and_(mask_x, mask_y), valid_geom))
                        if filtered.num_rows == 0:
                            continue
                        remaining = max_rows - collected
                        if filtered.num_rows > remaining:
                            filtered = filtered.slice(0, remaining)
                        keep_cols = [geom_col, *selected_attrs]
                        fast_tables.append(filtered.select(keep_cols))
                        collected += filtered.num_rows

                    t_render = time.perf_counter()
                    geom_field = pa.field(
                        "geometry",
                        pa.binary(),
                        metadata={
                            b"ARROW:extension:name": b"geoarrow.wkb",
                            b"ARROW:extension:metadata": json.dumps({"crs": "EPSG:4326"}).encode("utf-8"),
                        },
                    )
                    if fast_tables:
                        merged = (
                            pa.concat_tables(fast_tables, promote_options="default")
                            if len(fast_tables) > 1
                            else fast_tables[0]
                        )
                        out_arrays: list[pa.Array] = [merged[geom_col].cast(pa.binary()).combine_chunks()]
                        out_fields: list[pa.Field] = [geom_field]
                        for c in selected_attrs:
                            col_arr = merged[c].combine_chunks()
                            out_arrays.append(col_arr)
                            out_fields.append(pa.field(c, col_arr.type))
                        table = pa.Table.from_arrays(out_arrays, schema=pa.schema(out_fields))
                    else:
                        empty_fields = [geom_field] + [
                            pa.field(c, arrow_schema.field(c).type) for c in selected_attrs
                        ]
                        table = pa.Table.from_arrays(
                            [pa.array([], type=f.type) for f in empty_fields],
                            schema=pa.schema(empty_fields),
                        )
                    record_render_duration((time.perf_counter() - t_render) * 1000.0)
                    return table

                query_box = box(*bbox) if bbox is not None else None
                out_geoms: list[bytes] = []
                out_attrs: dict[str, list[Any]] = {c: [] for c in selected_attrs}

                for rg_idx in rg_indices:
                    if len(out_geoms) >= max_rows:
                        break
                    rg_table = pf.read_row_group(rg_idx, columns=cols_to_read)
                    raw_wkbs = rg_table[geom_col].to_pylist()
                    attr_lists = {c: rg_table[c].to_pylist() for c in selected_attrs}

                    for row_i, raw_wkb in enumerate(raw_wkbs):
                        if len(out_geoms) >= max_rows:
                            break
                        if raw_wkb is None:
                            continue
                        geom = from_wkb(raw_wkb)
                        if geom is None or geom.is_empty:
                            continue
                        if transformer is not None:
                            geom = shapely_transform(transformer.transform, geom)
                        if query_box is not None and not geom.intersects(query_box):
                            continue
                        out_geoms.append(to_wkb(geom))
                        for c in selected_attrs:
                            out_attrs[c].append(attr_lists[c][row_i])
        except ArcoReadError:
            raise
        except Exception as exc:
            raise ArcoReadError(
                f"Erreur lecture GeoParquet : {exc}",
                code="GEOPARQUET_READ_ERROR",
                status_code=502,
            ) from exc
        finally:
            record_upstream_duration((time.perf_counter() - t0) * 1000.0)

        t_render = time.perf_counter()
        geom_field = pa.field(
            "geometry",
            pa.binary(),
            metadata={
                b"ARROW:extension:name": b"geoarrow.wkb",
                b"ARROW:extension:metadata": json.dumps({"crs": "EPSG:4326"}).encode("utf-8"),
            },
        )
        arrays: list[pa.Array] = [pa.array(out_geoms, type=pa.binary())]
        fields: list[pa.Field] = [geom_field]
        for c in selected_attrs:
            arr = pa.array(out_attrs[c])
            arrays.append(arr)
            fields.append(pa.field(c, arr.type))

        table = pa.Table.from_arrays(arrays, schema=pa.schema(fields))
        record_render_duration((time.perf_counter() - t_render) * 1000.0)
        return table

    def query_geoarrow(
        self,
        source_url: str,
        *,
        bbox: tuple[float, float, float, float] | None = None,
        columns: list[str] | None = None,
        limit: int | None = None,
    ) -> bytes:
        """Retourne les entités filtrées sérialisées en flux binaire Apache Arrow IPC (GeoArrow)."""
        table = self.read_geoarrow_table(source_url, bbox=bbox, columns=columns, limit=limit)
        sink = io.BytesIO()
        with pa_ipc.new_stream(sink, table.schema) as writer:
            writer.write_table(table)
        set_cache_status("BYPASS")
        return sink.getvalue()

    def to_lonboard_layer(
        self,
        source_url: str,
        *,
        bbox: tuple[float, float, float, float] | None = None,
        columns: list[str] | None = None,
        limit: int | None = None,
    ) -> Any:
        """Helper optionnel d'interopérabilité : construit une couche `lonboard` depuis ce GeoParquet."""
        try:
            import geopandas as gpd
            from lonboard import PolygonLayer
        except ImportError as exc:
            raise ImportError(
                "Installez l'extra optionnel `pip install -e '.[notebooks]'` pour utiliser lonboard."
            ) from exc

        table = self.read_geoarrow_table(source_url, bbox=bbox, columns=columns, limit=limit)
        geoms = [from_wkb(w) for w in table["geometry"].to_pylist()]
        attrs = {c: table[c].to_pylist() for c in table.column_names if c != "geometry"}
        gdf = gpd.GeoDataFrame(attrs, geometry=geoms, crs="EPSG:4326")
        return PolygonLayer.from_geopandas(gdf)
