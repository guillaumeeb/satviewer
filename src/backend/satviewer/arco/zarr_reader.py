"""Lecteur Zarr / GeoZarr et Copernicus EOPF avec détection multi-résolutions et lecture par chunks."""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from typing import Any

import fsspec
import morecantile
import numpy as np
import zarr
from pyproj import CRS, Transformer
from rasterio.enums import Resampling
from rasterio.transform import Affine, from_bounds
from rasterio.warp import reproject, transform_bounds

from satviewer.arco.cog import ArcoReadError, compute_safe_minzoom
from satviewer.arco.models import (
    PointQueryResult,
    TileRenderParams,
    TileResult,
    ZarrGroupNode,
    ZarrTree,
    ZarrVariableNode,
)
from satviewer.arco.rendering import evaluate_spectral_expression, render_array_to_image
from satviewer.arco.zarr_v3 import ZarrV3HttpStore, is_zarr_v3_http_url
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
_EOPF_RES_RE = re.compile(r"^r(\d+)m$", re.IGNORECASE)
_X_COORD_CANDIDATES = ("x", "lon", "longitude", "X", "easting")
_Y_COORD_CANDIDATES = ("y", "lat", "latitude", "Y", "northing")


def _open_zarr_group(source_url: str) -> tuple[Any, int]:
    """Ouvre un store Zarr v2 ou v3 distant (HTTP/S3) ou local en lecture seule."""
    if source_url.startswith(("http://", "https://", "s3://")):
        mapper = fsspec.get_mapper(source_url)
        try:
            root = zarr.open_consolidated(mapper, mode="r")
            return root, _detect_zarr_version(root)
        except Exception:
            root = zarr.open_group(mapper, mode="r")
            return root, _detect_zarr_version(root)
    try:
        root = zarr.open_consolidated(source_url, mode="r")
        return root, _detect_zarr_version(root)
    except Exception:
        root = zarr.open_group(source_url, mode="r")
        return root, _detect_zarr_version(root)


def _detect_zarr_version(group: Any) -> int:
    metadata = getattr(group, "metadata", None)
    zarr_format = getattr(metadata, "zarr_format", None)
    if isinstance(zarr_format, int):
        return zarr_format
    return 2


def _extract_dims(arr: Any) -> list[str]:
    attrs = dict(getattr(arr, "attrs", {}) or {})
    dims = attrs.get("_ARRAY_DIMENSIONS")
    if isinstance(dims, list) and len(dims) == arr.ndim:
        return [str(d) for d in dims]
    dim_names = getattr(getattr(arr, "metadata", None), "dimension_names", None)
    if dim_names and len(dim_names) == arr.ndim:
        return [str(d) if d else f"dim_{i}" for i, d in enumerate(dim_names)]
    return [f"dim_{i}" for i in range(arr.ndim)]


def _extract_crs_from_group(group: Any, fallback_crs: str | None = None) -> str | None:
    """Détecte le CRS d'un groupe Zarr selon les conventions GeoZarr, CF, STAC/EOPF ou spatial_ref."""
    attrs = dict(getattr(group, "attrs", {}) or {})

    # 1. Attributs directs (GeoZarr / STAC / EOPF)
    for key in ("proj:epsg", "epsg"):
        if key in attrs and attrs[key]:
            return f"EPSG:{attrs[key]}"
    for key in ("proj:code", "_CRS", "crs", "spatial_ref"):
        val = attrs.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, dict):
            if "wkt" in val:
                return str(val["wkt"])
            if "epsg" in val:
                return f"EPSG:{val['epsg']}"

    # 2. Métadonnées STAC imbriquées EOPF (stac_discovery)
    stac_disc = attrs.get("stac_discovery")
    if isinstance(stac_disc, dict):
        props = stac_disc.get("properties") or {}
        if props.get("proj:epsg"):
            return f"EPSG:{props['proj:epsg']}"
        if props.get("proj:code"):
            return str(props["proj:code"])

    # 3. Variable scalaire CF spatial_ref / crs dans le groupe
    for var_name in ("spatial_ref", "crs", "CRS"):
        if var_name in group:
            v_attrs = dict(getattr(group[var_name], "attrs", {}) or {})
            for k in ("crs_wkt", "spatial_ref", "epsg_code"):
                if k in v_attrs and v_attrs[k]:
                    val = v_attrs[k]
                    return f"EPSG:{val}" if isinstance(val, int) else str(val)

    return fallback_crs


def _find_spatial_coords(group: Any, dims: list[str]) -> tuple[str | None, str | None]:
    """Trouve les noms des dimensions spatiales (y, x) d'une variable dans un groupe Zarr."""
    x_name = next((d for d in dims if d in _X_COORD_CANDIDATES and d in group), None)
    y_name = next((d for d in dims if d in _Y_COORD_CANDIDATES and d in group), None)
    if x_name and y_name:
        return y_name, x_name

    # Repli sur les 2 dernières dimensions si des tableaux de coordonnées x/y existent dans le groupe
    if len(dims) >= 2:
        for cand_x in _X_COORD_CANDIDATES:
            if cand_x in group:
                x_name = cand_x
                break
        for cand_y in _Y_COORD_CANDIDATES:
            if cand_y in group:
                y_name = cand_y
                break
        if x_name and y_name:
            return y_name, x_name
    return None, None


def _compute_bounds_from_coords(
    x_vals: np.ndarray,
    y_vals: np.ndarray,
    crs_str: str,
) -> tuple[float, float, float, float]:
    """Calcule l'emprise WGS84 d'une grille 1D (x, y) dans son CRS natif."""
    dx = abs(float(x_vals[1] - x_vals[0])) / 2.0 if x_vals.size > 1 else 0.0
    dy = abs(float(y_vals[1] - y_vals[0])) / 2.0 if y_vals.size > 1 else 0.0
    minx = float(np.min(x_vals)) - dx
    maxx = float(np.max(x_vals)) + dx
    miny = float(np.min(y_vals)) - dy
    maxy = float(np.max(y_vals)) + dy

    src_crs = CRS.from_user_input(crs_str)
    if src_crs.to_epsg() == 4326:
        return (minx, miny, maxx, maxy)
    w, s, e, n = transform_bounds(src_crs, "EPSG:4326", minx, miny, maxx, maxy, densify_pts=16)
    return (float(w), float(s), float(e), float(n))


def _resolve_multiscale_candidates(
    root: Any,
    group_path: str,
    var_name: str,
) -> list[tuple[str, float, str]]:
    """Détecte les niveaux de pyramide disponibles pour une variable (GeoZarr multiscales ou EOPF rXXm).

    Retourne une liste triée du plus grossier au plus fin : ``[(label, pixel_size_approx, target_group_path)]``.
    """
    candidates: list[tuple[str, float, str]] = []
    norm_group = group_path.strip("/")
    parent_path = "/".join(norm_group.split("/")[:-1]) if "/" in norm_group else ""
    leaf_name = norm_group.split("/")[-1] if norm_group else ""

    # Cas A : Hiérarchie Copernicus EOPF (ex. measurements/reflectance/r10m, r20m, r60m)
    if _EOPF_RES_RE.match(leaf_name):
        parent = root[parent_path] if parent_path else root
        for sub_name, sub_obj in parent.groups():
            match = _EOPF_RES_RE.match(sub_name)
            if match and var_name in sub_obj:
                res_m = float(match.group(1))
                sub_path = f"{parent_path}/{sub_name}".strip("/")
                candidates.append((sub_name, res_m, sub_path))
        if candidates:
            # Tri décroissant de la résolution en mètres (60m -> 20m -> 10m)
            candidates.sort(key=lambda item: item[1], reverse=True)
            return candidates

    # Cas B : GeoZarr / OME-NGFF multiscales dans les attributs du groupe parent ou racine
    target_parent = root[parent_path] if parent_path else root
    ms = dict(getattr(target_parent, "attrs", {}) or {}).get("multiscales")
    if isinstance(ms, list) and ms and isinstance(ms[0], dict):
        datasets = ms[0].get("datasets") or []
        for idx, ds in enumerate(datasets):
            ds_path = str(ds.get("path", "")).strip("/")
            full_path = f"{parent_path}/{ds_path}".strip("/") if parent_path else ds_path
            if full_path in root and var_name in root[full_path]:
                # Estime la résolution via le pas de coordonnée x
                sub = root[full_path]
                res_est = float(2**idx)
                for cx in _X_COORD_CANDIDATES:
                    if cx in sub and len(sub[cx]) > 1:
                        res_est = abs(float(sub[cx][1] - sub[cx][0]))
                        break
                candidates.append((f"level-{ds_path or idx}", res_est, full_path))
        if candidates:
            candidates.sort(key=lambda item: item[1], reverse=True)
            return candidates

    # Cas C : Niveau unique
    return [("native", 0.0, norm_group)]


def _pick_level_for_zoom(
    candidates: list[tuple[str, float, str]],
    z: int,
    tile_size: int,
    is_geographic_crs: bool,
) -> tuple[str, str]:
    """Choisit le niveau de pyramide le plus proche de la résolution cible au zoom z."""
    if len(candidates) <= 1:
        return candidates[0][0], candidates[0][2]

    # Résolution cible de la tuile Web Mercator en mètres/pixel
    target_res_m = (40_075_016.686 / (2**z)) / max(1, tile_size)

    # Normalise chaque candidat en mètres/pixel (les groupes EOPF rXXm sont déjà en mètres)
    normalized: list[tuple[str, float, str]] = []
    for label, res_val, path in candidates:
        res_m = res_val
        if is_geographic_crs and not _EOPF_RES_RE.match(label):
            res_m = res_val * 111_320.0
        normalized.append((label, res_m, path))

    # Choisit le niveau le plus grossier qui reste <= 1.25 * target_res_m, sinon le plus fin
    eligible = [c for c in normalized if c[1] > 0 and c[1] <= target_res_m * 1.25]
    if eligible:
        return eligible[0][0], eligible[0][2]
    return normalized[-1][0], normalized[-1][2]


class ZarrReader:
    """Lecteur Zarr v2/v3 et GeoZarr/EOPF avec introspection arborescente et lecture partielle par chunks."""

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

    def _try_open_v3(self, safe_url: str) -> ZarrV3HttpStore | None:
        if not is_zarr_v3_http_url(safe_url):
            return None
        try:
            return ZarrV3HttpStore(
                safe_url,
                cache=self._cache,
                timeout=self._settings.http_timeout_seconds,
            )
        except Exception:
            return None

    def _inspect_tree_v3(self, source_url: str, store: ZarrV3HttpStore) -> ZarrTree:
        """Construit l'arbre ZarrTree à partir des métadonnées consolidées d'un store Zarr v3 / GeoZarr."""
        coord_names = set(_X_COORD_CANDIDATES) | set(_Y_COORD_CANDIDATES) | {"spatial_ref", "crs", "time", "band"}
        flat_vars: list[ZarrVariableNode] = []
        multiscale_levels: set[str] = set()
        is_eopf = False
        global_bounds: tuple[float, float, float, float] | None = None
        global_crs: str | None = None

        # Regroupe les niveaux multi-résolutions disponibles par parent (ex. measurements/reflectance)
        levels_by_parent: dict[str, list[tuple[str, float, str]]] = {}
        for path, node in store.metadata.items():
            if node.get("node_type") != "group":
                continue
            attrs = node.get("attributes") or {}
            ms = attrs.get("multiscales")
            if isinstance(ms, dict) and isinstance(ms.get("layout"), list):
                cands: list[tuple[str, float, str]] = []
                for item in ms["layout"]:
                    asset_name = str(item.get("asset", "")).strip("/")
                    st = item.get("spatial:transform")
                    res_m = abs(float(st[0])) if isinstance(st, list) and st else 0.0
                    sub_path = f"{path}/{asset_name}".strip("/")
                    if asset_name:
                        cands.append((asset_name, res_m, sub_path))
                        multiscale_levels.add(asset_name)
                if cands:
                    cands.sort(key=lambda c: c[1], reverse=True)
                    levels_by_parent[path.strip("/")] = cands
                    is_eopf = True

        for path, node in sorted(store.metadata.items()):
            if node.get("node_type") != "array":
                continue
            shape = [int(s) for s in (node.get("shape") or [])]
            if len(shape) < 2:
                continue
            group_path, var_name = path.rsplit("/", 1) if "/" in path else ("", path)
            if var_name in coord_names:
                continue
            dims = [str(d) for d in (node.get("dimension_names") or [f"dim_{i}" for i in range(len(shape))])]
            if "x" not in dims or "y" not in dims:
                continue

            crs_str = store.group_crs(group_path) or "EPSG:4326"
            bounds = store.group_bounds_wgs84(group_path)
            if bounds is None:
                continue
            if global_bounds is None:
                global_bounds = bounds
            if global_crs is None:
                global_crs = crs_str

            parent_path = group_path.rsplit("/", 1)[0] if "/" in group_path else ""
            if _EOPF_RES_RE.match(group_path.split("/")[-1]):
                is_eopf = True
            levels = [c[0] for c in levels_by_parent.get(parent_path, [])] or ["native"]
            non_spatial = {d: shape[i] for i, d in enumerate(dims) if d not in {"x", "y"}}

            flat_vars.append(
                ZarrVariableNode(
                    path=path,
                    name=var_name,
                    group=group_path,
                    shape=shape,
                    dims=dims,
                    dtype=str(node.get("data_type", "float32")),
                    spatial_dims=("y", "x"),
                    non_spatial_dims=non_spatial,
                    resolution_levels=levels,
                    crs=crs_str,
                    bounds_wgs84=bounds,
                )
            )

        root_node = ZarrGroupNode(path="/", name="/", variables=flat_vars[:50], subgroups=[])
        return ZarrTree(
            source_url=source_url,
            zarr_version=3,
            is_eopf=is_eopf,
            is_geozarr=True,
            crs=global_crs,
            bounds_wgs84=global_bounds,
            multiscale_levels=sorted(multiscale_levels),
            minzoom=4 if multiscale_levels else 8,
            maxzoom=16,
            root=root_node,
            flat_variables=flat_vars,
        )

    def _read_v3_variable_tile(
        self,
        store: ZarrV3HttpStore,
        group_path: str,
        var_name: str,
        z: int,
        x: int,
        y: int,
        *,
        tile_size: int,
        resampling: str,
    ) -> tuple[np.ndarray, np.ndarray, str] | None:
        """Sélectionne le niveau GeoZarr v3 optimal, lit la fenêtre de chunks par Range Request et reprojette."""
        norm_group = group_path.strip("/")
        parent_path = norm_group.rsplit("/", 1)[0] if "/" in norm_group else ""
        parent_node = store.get_node(parent_path) or {}
        ms = (parent_node.get("attributes") or {}).get("multiscales")

        candidates: list[tuple[str, float, str]] = []
        if isinstance(ms, dict) and isinstance(ms.get("layout"), list):
            for entry in ms["layout"]:
                asset = str(entry.get("asset", "")).strip("/")
                cand_grp = f"{parent_path}/{asset}".strip("/")
                cand_arr = f"{cand_grp}/{var_name}"
                if store.get_node(cand_arr) is not None:
                    st = entry.get("spatial:transform")
                    res_m = abs(float(st[0])) if isinstance(st, list) and st else 0.0
                    candidates.append((asset, res_m, cand_grp))
            candidates.sort(key=lambda c: c[1], reverse=True)

        if not candidates:
            candidates = [("native", 0.0, norm_group)]

        crs_str = store.group_crs(norm_group) or "EPSG:4326"
        src_crs = CRS.from_user_input(crs_str)
        level_label, chosen_group = _pick_level_for_zoom(
            candidates, z, tile_size, src_crs.to_epsg() == 4326
        )

        tr_info = store.group_spatial_transform(chosen_group)
        if not tr_info:
            return None
        affine, (height, width) = tr_info

        tile_bounds_3857 = WEB_MERCATOR_TMS.xy_bounds(morecantile.Tile(x=x, y=y, z=z))
        dst_left, dst_bottom, dst_right, dst_top = (
            tile_bounds_3857.left,
            tile_bounds_3857.bottom,
            tile_bounds_3857.right,
            tile_bounds_3857.top,
        )
        src_left, src_bottom, src_right, src_top = transform_bounds(
            "EPSG:3857", src_crs, dst_left, dst_bottom, dst_right, dst_top, densify_pts=8
        )

        # Convertit la bbox native en indices (row, col) via l'inverse de spatial:transform
        inv = ~affine
        corners = [
            inv * (src_left, src_bottom),
            inv * (src_right, src_top),
            inv * (src_left, src_top),
            inv * (src_right, src_bottom),
        ]
        cols = [c[0] for c in corners]
        rows = [c[1] for c in corners]
        x0 = max(0, int(math.floor(min(cols))) - 2)
        x1 = min(width, int(math.ceil(max(cols))) + 2)
        y0 = max(0, int(math.floor(min(rows))) - 2)
        y1 = min(height, int(math.ceil(max(rows))) + 2)
        if x1 <= x0 or y1 <= y0:
            return None

        arr_path = f"{chosen_group}/{var_name}".strip("/")
        raw_sub = store.read_2d_window(arr_path, y0, y1, x0, x1).astype(np.float32)

        node = store.get_node(arr_path) or {}
        v_attrs = node.get("attributes") or {}
        fill_val = v_attrs.get("_FillValue", node.get("fill_value"))
        if fill_val is not None and isinstance(fill_val, (int, float)) and not math.isnan(float(fill_val)):
            raw_sub = np.where(raw_sub == float(fill_val), np.nan, raw_sub)
        if isinstance(v_attrs.get("scale_factor"), (int, float)):
            raw_sub = raw_sub * float(v_attrs["scale_factor"])
        if isinstance(v_attrs.get("add_offset"), (int, float)):
            raw_sub = raw_sub + float(v_attrs["add_offset"])

        # Transformée affine exacte de la sous-fenêtre [y0:y1, x0:x1]
        win_origin_x, win_origin_y = affine * (x0, y0)
        src_transform = Affine(affine.a, affine.b, win_origin_x, affine.d, affine.e, win_origin_y)
        dst_transform = from_bounds(dst_left, dst_bottom, dst_right, dst_top, tile_size, tile_size)

        dst_array = np.full((tile_size, tile_size), np.nan, dtype=np.float32)
        resamp_map = {
            "nearest": Resampling.nearest,
            "bilinear": Resampling.bilinear,
            "cubic": Resampling.cubic,
        }
        reproject(
            source=raw_sub,
            destination=dst_array,
            src_transform=src_transform,
            src_crs=src_crs,
            src_nodata=float("nan"),
            dst_transform=dst_transform,
            dst_crs="EPSG:3857",
            dst_nodata=np.nan,
            resampling=resamp_map.get(resampling.lower(), Resampling.bilinear),
        )
        mask = np.isfinite(dst_array)
        if not np.any(mask):
            return None
        return dst_array, mask, level_label

    def inspect_tree(self, source_url: str) -> ZarrTree:
        """Inspecte l'arborescence d'un store Zarr/GeoZarr/EOPF sans lire les chunks de données."""
        safe_url = self._guard.validate_remote_url(source_url)
        cache_key = f"zarr:tree:{safe_url}"
        cached = self._cache.get(cache_key)
        if isinstance(cached, ZarrTree):
            set_cache_status("HIT")
            return cached

        t0 = time.perf_counter()
        try:
            v3_store = self._try_open_v3(safe_url)
            if v3_store is not None:
                tree = self._inspect_tree_v3(source_url, v3_store)
                set_cache_status("MISS")
                self._cache.set(cache_key, tree, ttl_seconds=self._settings.metadata_cache_ttl_seconds)
                return tree

            root, zarr_version = _open_zarr_group(safe_url)
            root_crs = _extract_crs_from_group(root)
            flat_vars: list[ZarrVariableNode] = []
            multiscale_levels: set[str] = set()
            is_eopf = False
            is_geozarr = bool(dict(getattr(root, "attrs", {}) or {}).get("multiscales"))
            global_bounds: tuple[float, float, float, float] | None = None
            global_crs: str | None = root_crs

            def _walk(grp: Any, path: str, inherited_crs: str | None) -> ZarrGroupNode:
                nonlocal is_eopf, is_geozarr, global_bounds, global_crs
                grp_crs = _extract_crs_from_group(grp, inherited_crs)
                grp_attrs = dict(getattr(grp, "attrs", {}) or {})
                if grp_attrs.get("multiscales"):
                    is_geozarr = True
                if "stac_discovery" in grp_attrs or _EOPF_RES_RE.match(path.split("/")[-1] if path else ""):
                    is_eopf = True

                var_nodes: list[ZarrVariableNode] = []
                coord_names = set(_X_COORD_CANDIDATES) | set(_Y_COORD_CANDIDATES) | {"spatial_ref", "crs", "time", "band"}

                for arr_name, arr in grp.arrays():
                    if arr_name in coord_names or arr.ndim < 2:
                        continue
                    dims = _extract_dims(arr)
                    y_dim, x_dim = _find_spatial_coords(grp, dims)
                    if not (y_dim and x_dim):
                        continue

                    eff_crs = grp_crs or "EPSG:4326"
                    global_crs = global_crs or eff_crs
                    bounds_wgs84: tuple[float, float, float, float] | None = None
                    try:
                        x_vals = np.asarray(grp[x_dim][:], dtype=np.float64)
                        y_vals = np.asarray(grp[y_dim][:], dtype=np.float64)
                        bounds_wgs84 = _compute_bounds_from_coords(x_vals, y_vals, eff_crs)
                        if global_bounds is None:
                            global_bounds = bounds_wgs84
                    except Exception:
                        bounds_wgs84 = None

                    non_spatial = {
                        d: int(arr.shape[i])
                        for i, d in enumerate(dims)
                        if d not in {x_dim, y_dim}
                    }
                    cands = _resolve_multiscale_candidates(root, path, arr_name)
                    levels = [c[0] for c in cands]
                    for lv in levels:
                        if lv != "native":
                            multiscale_levels.add(lv)

                    full_path = f"{path}/{arr_name}".strip("/")
                    node = ZarrVariableNode(
                        path=full_path,
                        name=arr_name,
                        group=path,
                        shape=[int(s) for s in arr.shape],
                        dims=dims,
                        dtype=str(arr.dtype),
                        spatial_dims=(y_dim, x_dim),
                        non_spatial_dims=non_spatial,
                        resolution_levels=levels,
                        crs=eff_crs,
                        bounds_wgs84=bounds_wgs84,
                    )
                    var_nodes.append(node)
                    flat_vars.append(node)

                sub_nodes: list[ZarrGroupNode] = []
                for sub_name, sub_grp in grp.groups():
                    sub_path = f"{path}/{sub_name}".strip("/")
                    sub_nodes.append(_walk(sub_grp, sub_path, grp_crs))

                return ZarrGroupNode(
                    path=path or "/",
                    name=path.split("/")[-1] if path else "/",
                    variables=var_nodes,
                    subgroups=sub_nodes,
                )

            tree_root = _walk(root, "", root_crs)

            # Garde-fou minzoom basé sur la variable la plus grande et les niveaux détectés
            minzoom = 0
            if flat_vars and global_bounds is not None:
                ref_var = flat_vars[0]
                height, width = ref_var.shape[-2], ref_var.shape[-1]
                approx_ovr = [max(1, 2**i) for i in range(max(1, len(multiscale_levels)))]
                minzoom = compute_safe_minzoom(
                    global_bounds,
                    width,
                    height,
                    approx_ovr if len(multiscale_levels) > 1 else [],
                    self._settings.max_source_pixels_per_tile,
                )

            tree = ZarrTree(
                source_url=source_url,
                zarr_version=zarr_version,
                is_eopf=is_eopf,
                is_geozarr=is_geozarr or bool(global_crs),
                crs=global_crs,
                bounds_wgs84=global_bounds,
                multiscale_levels=sorted(multiscale_levels),
                minzoom=minzoom,
                maxzoom=16,
                root=tree_root,
                flat_variables=flat_vars,
            )
        except Exception as exc:
            raise ArcoReadError(
                f"Impossible d'inspecter le store Zarr/GeoZarr : {exc}",
                code="ZARR_INSPECT_ERROR",
                status_code=502,
            ) from exc
        finally:
            record_upstream_duration((time.perf_counter() - t0) * 1000.0)

        set_cache_status("MISS")
        self._cache.set(cache_key, tree, ttl_seconds=self._settings.metadata_cache_ttl_seconds)
        return tree

    def _read_variable_tile_array(
        self,
        root: Any,
        group_path: str,
        var_name: str,
        z: int,
        x: int,
        y: int,
        *,
        tile_size: int,
        resampling: str,
        dim_selection: dict[str, int | str],
    ) -> tuple[np.ndarray, np.ndarray, str] | None:
        """Lit uniquement les chunks Zarr intersectant la tuile (z, x, y) et reprojette en Web Mercator."""
        base_grp = root[group_path] if group_path else root
        crs_str = _extract_crs_from_group(base_grp) or _extract_crs_from_group(root) or "EPSG:4326"
        src_crs = CRS.from_user_input(crs_str)
        is_geo = src_crs.to_epsg() == 4326

        candidates = _resolve_multiscale_candidates(root, group_path, var_name)
        level_label, chosen_group_path = _pick_level_for_zoom(candidates, z, tile_size, is_geo)
        grp = root[chosen_group_path] if chosen_group_path else root
        arr = grp[var_name]
        dims = _extract_dims(arr)
        y_dim, x_dim = _find_spatial_coords(grp, dims)
        if not (y_dim and x_dim):
            raise ArcoReadError(
                f"Coordonnées spatiales introuvables pour la variable Zarr '{var_name}'.",
                code="ZARR_NO_COORDS",
                status_code=400,
            )

        x_coords = np.asarray(grp[x_dim][:], dtype=np.float64)
        y_coords = np.asarray(grp[y_dim][:], dtype=np.float64)

        # Emprise de la tuile cible en Web Mercator (EPSG:3857)
        tile_bounds_3857 = WEB_MERCATOR_TMS.xy_bounds(morecantile.Tile(x=x, y=y, z=z))
        dst_left, dst_bottom, dst_right, dst_top = (
            tile_bounds_3857.left,
            tile_bounds_3857.bottom,
            tile_bounds_3857.right,
            tile_bounds_3857.top,
        )

        # Reprojection de l'emprise de la tuile vers le CRS natif du Zarr
        src_left, src_bottom, src_right, src_top = transform_bounds(
            "EPSG:3857",
            src_crs,
            dst_left,
            dst_bottom,
            dst_right,
            dst_top,
            densify_pts=8,
        )

        # Sélection des indices x et y intersectant la tuile (marge de 2 pixels)
        x_asc = x_coords.size <= 1 or x_coords[1] >= x_coords[0]
        y_asc = y_coords.size <= 1 or y_coords[1] >= y_coords[0]

        x_indices = np.where((x_coords >= src_left) & (x_coords <= src_right))[0]
        y_indices = np.where((y_coords >= src_bottom) & (y_coords <= src_top))[0]
        if x_indices.size == 0 or y_indices.size == 0:
            # Vérifie s'il y a tout de même chevauchement d'emprise (ex. tuile plus petite qu'un pixel)
            if (
                src_right < float(np.min(x_coords))
                or src_left > float(np.max(x_coords))
                or src_top < float(np.min(y_coords))
                or src_bottom > float(np.max(y_coords))
            ):
                return None
            x_idx = int(np.argmin(np.abs(x_coords - (src_left + src_right) / 2.0)))
            y_idx = int(np.argmin(np.abs(y_coords - (src_bottom + src_top) / 2.0)))
            x_indices = np.array([x_idx])
            y_indices = np.array([y_idx])

        x0 = max(0, int(x_indices[0]) - 2)
        x1 = min(int(x_coords.size), int(x_indices[-1]) + 3)
        y0 = max(0, int(y_indices[0]) - 2)
        y1 = min(int(y_coords.size), int(y_indices[-1]) + 3)

        # Garde-fou volume pixels bruts lus pour cette tuile
        read_pixels = (x1 - x0) * (y1 - y0)
        step = 1
        if read_pixels > self._settings.max_source_pixels_per_tile:
            step = max(1, int(math.ceil(math.sqrt(read_pixels / self._settings.max_source_pixels_per_tile))))

        # Construction du tuple d'indexation Zarr (tranches non spatiales + slices x/y)
        indexers: list[Any] = []
        spatial_order: list[str] = []
        for dim_name in dims:
            if dim_name == y_dim:
                indexers.append(slice(y0, y1, step))
                spatial_order.append("y")
            elif dim_name == x_dim:
                indexers.append(slice(x0, x1, step))
                spatial_order.append("x")
            else:
                sel_val = dim_selection.get(dim_name, 0)
                indexers.append(int(sel_val) if isinstance(sel_val, (int, str)) and str(sel_val).isdigit() else 0)

        subset = np.asarray(arr[tuple(indexers)], dtype=np.float32)
        if spatial_order == ["x", "y"]:
            subset = subset.T

        sub_x = x_coords[x0:x1:step]
        sub_y = y_coords[y0:y1:step]

        # Normalise l'orientation en Nord-en-haut (y décroissant) et Est-à-droite (x croissant)
        if not x_asc:
            subset = subset[:, ::-1]
            sub_x = sub_x[::-1]
        if y_asc:
            subset = subset[::-1, :]
            sub_y = sub_y[::-1]

        # Applique _FillValue / scale_factor / add_offset CF si présents
        v_attrs = dict(getattr(arr, "attrs", {}) or {})
        fill_val = v_attrs.get("_FillValue")
        if fill_val is None:
            fill_val = getattr(arr, "fill_value", None)

        src_nodata = float("nan")
        if fill_val is not None and isinstance(fill_val, (int, float)) and not math.isnan(float(fill_val)):
            subset = np.where(subset == float(fill_val), np.nan, subset)

        scale_factor = v_attrs.get("scale_factor")
        add_offset = v_attrs.get("add_offset")
        if isinstance(scale_factor, (int, float)):
            subset = subset * float(scale_factor)
        if isinstance(add_offset, (int, float)):
            subset = subset + float(add_offset)

        dx = abs(float(sub_x[1] - sub_x[0])) / 2.0 if sub_x.size > 1 else 1e-4
        dy = abs(float(sub_y[1] - sub_y[0])) / 2.0 if sub_y.size > 1 else 1e-4
        src_transform = from_bounds(
            float(np.min(sub_x)) - dx,
            float(np.min(sub_y)) - dy,
            float(np.max(sub_x)) + dx,
            float(np.max(sub_y)) + dy,
            subset.shape[1],
            subset.shape[0],
        )
        dst_transform = from_bounds(dst_left, dst_bottom, dst_right, dst_top, tile_size, tile_size)

        dst_array = np.full((tile_size, tile_size), np.nan, dtype=np.float32)
        resamp_map = {
            "nearest": Resampling.nearest,
            "bilinear": Resampling.bilinear,
            "cubic": Resampling.cubic,
        }
        reproject(
            source=subset,
            destination=dst_array,
            src_transform=src_transform,
            src_crs=src_crs,
            src_nodata=src_nodata,
            dst_transform=dst_transform,
            dst_crs="EPSG:3857",
            dst_nodata=np.nan,
            resampling=resamp_map.get(resampling.lower(), Resampling.bilinear),
        )
        mask = np.isfinite(dst_array)
        if not np.any(mask):
            return None
        return dst_array, mask, level_label

    def read_tile(
        self,
        source_url: str,
        z: int,
        x: int,
        y: int,
        params: TileRenderParams,
    ) -> TileResult | None:
        """Génère une tuile PNG/WebP pour une ou plusieurs variables Zarr/GeoZarr."""
        safe_url = self._guard.validate_remote_url(source_url)
        tile_size = min(params.tile_size, self._settings.max_tile_size)
        variables = params.variables or []
        if not variables:
            raise ArcoReadError(
                "Au moins une variable Zarr doit être spécifiée.",
                code="ZARR_VARIABLE_REQUIRED",
                status_code=400,
            )

        cache_payload = {
            "url": safe_url,
            "z": z,
            "x": x,
            "y": y,
            "params": params.model_dump(exclude_none=True),
        }
        cache_key = f"zarr:tile:{hashlib.sha256(json.dumps(cache_payload, sort_keys=True, default=str).encode()).hexdigest()}"
        cached = self._cache.get(cache_key)
        if isinstance(cached, TileResult):
            set_cache_status("HIT")
            set_overview_level(cached.overview_level)
            return cached.model_copy(update={"cache_status": "HIT", "upstream_ms": 0.0})

        t0 = time.perf_counter()
        try:
            v3_store = self._try_open_v3(safe_url)
            root = None if v3_store is not None else _open_zarr_group(safe_url)[0]
            arrays: list[np.ndarray] = []
            named_vars: dict[str, np.ndarray] = {}
            combined_mask: np.ndarray | None = None
            level_label: str | None = None

            for var_spec in variables:
                if "/" in var_spec:
                    grp_path, var_name = var_spec.rsplit("/", 1)
                else:
                    grp_path, var_name = (params.group or "").strip("/"), var_spec

                if v3_store is not None:
                    res = self._read_v3_variable_tile(
                        v3_store,
                        grp_path,
                        var_name,
                        z,
                        x,
                        y,
                        tile_size=tile_size,
                        resampling=params.resampling,
                    )
                else:
                    res = self._read_variable_tile_array(
                        root,
                        grp_path,
                        var_name,
                        z,
                        x,
                        y,
                        tile_size=tile_size,
                        resampling=params.resampling,
                        dim_selection=params.dim_selection,
                    )
                if res is None:
                    return None
                arr_2d, msk, level_label = res
                arrays.append(arr_2d)
                named_vars[var_name] = arr_2d
                named_vars[f"b{len(arrays)}"] = arr_2d
                combined_mask = msk if combined_mask is None else (combined_mask & msk)
        except ArcoReadError:
            raise
        except Exception as exc:
            raise ArcoReadError(
                f"Erreur lecture tuile Zarr ({z}/{x}/{y}) : {exc}",
                code="ZARR_TILE_ERROR",
                status_code=502,
            ) from exc
        finally:
            record_upstream_duration((time.perf_counter() - t0) * 1000.0)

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

        result = TileResult(
            content=content,
            media_type=media_type,
            overview_level=level_label,
            cache_status="MISS",
        )
        set_cache_status("MISS")
        set_overview_level(level_label)
        self._cache.set(cache_key, result, ttl_seconds=self._settings.tile_cache_ttl_seconds)
        return result

    def point_query(
        self,
        source_url: str,
        lon: float,
        lat: float,
        *,
        group: str = "",
        variables: list[str],
        dim_selection: dict[str, int | str] | None = None,
    ) -> PointQueryResult:
        """Retourne les valeurs réelles des variables Zarr au point géographique (lon, lat)."""
        safe_url = self._guard.validate_remote_url(source_url)
        sel = dim_selection or {}
        values: dict[str, float | None] = {}
        t0 = time.perf_counter()
        try:
            v3_store = self._try_open_v3(safe_url)
            if v3_store is not None:
                for var_spec in variables:
                    if "/" in var_spec:
                        grp_path, var_name = var_spec.rsplit("/", 1)
                    else:
                        grp_path, var_name = group.strip("/"), var_spec
                    arr_path = f"{grp_path}/{var_name}".strip("/")
                    values[var_name] = v3_store.sample_point(arr_path, grp_path, lon, lat)
                return PointQueryResult(lon=lon, lat=lat, values=values, source_format="zarr")

            root, _ = _open_zarr_group(safe_url)
            for var_spec in variables:
                if "/" in var_spec:
                    grp_path, var_name = var_spec.rsplit("/", 1)
                else:
                    grp_path, var_name = group.strip("/"), var_spec

                grp = root[grp_path] if grp_path else root
                arr = grp[var_name]
                dims = _extract_dims(arr)
                y_dim, x_dim = _find_spatial_coords(grp, dims)
                if not (y_dim and x_dim):
                    values[var_name] = None
                    continue

                crs_str = _extract_crs_from_group(grp) or _extract_crs_from_group(root) or "EPSG:4326"
                src_crs = CRS.from_user_input(crs_str)
                if src_crs.to_epsg() == 4326:
                    px, py = lon, lat
                else:
                    transformer = Transformer.from_crs("EPSG:4326", src_crs, always_xy=True)
                    px, py = transformer.transform(lon, lat)

                x_coords = np.asarray(grp[x_dim][:], dtype=np.float64)
                y_coords = np.asarray(grp[y_dim][:], dtype=np.float64)
                if (
                    px < float(np.min(x_coords))
                    or px > float(np.max(x_coords))
                    or py < float(np.min(y_coords))
                    or py > float(np.max(y_coords))
                ):
                    values[var_name] = None
                    continue

                xi = int(np.argmin(np.abs(x_coords - px)))
                yi = int(np.argmin(np.abs(y_coords - py)))

                idx_tuple = tuple(
                    yi
                    if d == y_dim
                    else xi
                    if d == x_dim
                    else int(sel.get(d, 0))
                    for d in dims
                )
                raw_val = float(arr[idx_tuple])
                v_attrs = dict(getattr(arr, "attrs", {}) or {})
                fill_val = v_attrs.get("_FillValue")
                if (fill_val is not None and raw_val == float(fill_val)) or not math.isfinite(raw_val):
                    values[var_name] = None
                else:
                    if isinstance(v_attrs.get("scale_factor"), (int, float)):
                        raw_val *= float(v_attrs["scale_factor"])
                    if isinstance(v_attrs.get("add_offset"), (int, float)):
                        raw_val += float(v_attrs["add_offset"])
                    values[var_name] = raw_val
        except Exception as exc:
            raise ArcoReadError(
                f"Erreur lors de l'interrogation Zarr ({lon}, {lat}) : {exc}",
                code="ZARR_POINT_ERROR",
                status_code=400,
            ) from exc
        finally:
            record_upstream_duration((time.perf_counter() - t0) * 1000.0)

        return PointQueryResult(lon=lon, lat=lat, values=values, source_format="zarr")
