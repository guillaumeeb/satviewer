"""Lecteur natif Zarr v3 / GeoZarr (consolidated_metadata + sharding_indexed + Blosc/Gzip) via HTTP Range."""

from __future__ import annotations

import gzip
import math
import zlib
from typing import Any, Literal

import httpx
import numpy as np
from numcodecs import Blosc
from pyproj import CRS, Transformer
from rasterio.transform import Affine
from rasterio.warp import transform_bounds

from satviewer.arco.cog import ArcoReadError
from satviewer.infra.cache import CacheStore


def _numpy_dtype(zarr_dtype: Any) -> np.dtype[Any]:
    if isinstance(zarr_dtype, str):
        return np.dtype(zarr_dtype)
    return np.dtype("float32")


def _decode_bytes_pipeline(
    raw: bytes,
    codecs: list[dict[str, Any]],
    chunk_shape: tuple[int, ...],
    dtype: np.dtype[Any],
) -> np.ndarray:
    """Applique en sens inverse le pipeline de codecs Zarr v3 (compression -> endianness -> ndarray)."""
    data = raw
    endian_prefix: Literal["<", ">"] = "<"

    # Parcourt les codecs en ordre inverse (du plus externe au plus interne)
    for codec in reversed(codecs):
        name = str(codec.get("name", "")).lower()
        cfg = codec.get("configuration") or {}
        if name == "blosc":
            data = bytes(Blosc().decode(data))
        elif name == "gzip":
            data = gzip.decompress(data)
        elif name == "zlib":
            data = zlib.decompress(data)
        elif name == "crc32c":
            # Supprime les 4 octets de checksum CRC32C en fin de tampon
            data = data[:-4]
        elif name == "bytes":
            endian = str(cfg.get("endian", "little")).lower()
            endian_prefix = ">" if endian == "big" else "<"

    dt = dtype.newbyteorder(endian_prefix) if dtype.itemsize > 1 else dtype
    expected = int(np.prod(chunk_shape))
    arr = np.frombuffer(data, dtype=dt, count=expected)
    return arr.reshape(chunk_shape)


class ZarrV3HttpStore:
    """Client léger Zarr v3 HTTP/HTTPS exploitant `zarr.json` consolidé et les HTTP Range Requests sur shards."""

    def __init__(
        self,
        base_url: str,
        *,
        cache: CacheStore,
        timeout: float = 20.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._cache = cache
        self._timeout = timeout
        self.root_meta: dict[str, Any] = self._load_root_metadata()
        self.metadata: dict[str, dict[str, Any]] = dict(
            (self.root_meta.get("consolidated_metadata") or {}).get("metadata") or {}
        )

    def _load_root_metadata(self) -> dict[str, Any]:
        cache_key = f"zarr3:root:{self.base_url}"
        cached = self._cache.get(cache_key)
        if isinstance(cached, dict):
            return cached
        with httpx.Client(timeout=self._timeout, follow_redirects=True) as client:
            resp = client.get(f"{self.base_url}/zarr.json")
            resp.raise_for_status()
            data = resp.json()
        if not isinstance(data, dict) or data.get("zarr_format") != 3:
            raise ValueError("Store Zarr v3 invalide (zarr_format != 3).")
        self._cache.set(cache_key, data, ttl_seconds=600)
        return data

    def get_node(self, path: str) -> dict[str, Any] | None:
        norm = path.strip("/")
        if not norm:
            return self.root_meta
        return self.metadata.get(norm)

    def group_crs(self, group_path: str) -> str | None:
        parts = [p for p in group_path.strip("/").split("/") if p]
        for depth in range(len(parts), -1, -1):
            sub = "/".join(parts[:depth])
            node = self.get_node(sub)
            if not node:
                continue
            attrs = node.get("attributes") or {}
            if attrs.get("proj:code"):
                return str(attrs["proj:code"])
            if attrs.get("proj:epsg"):
                return f"EPSG:{attrs['proj:epsg']}"
            # Cherche une variable spatial_ref dans ce groupe
            sref_path = f"{sub}/spatial_ref".strip("/")
            sref = self.get_node(sref_path)
            if sref:
                s_attrs = sref.get("attributes") or {}
                if s_attrs.get("spatial_ref"):
                    return str(s_attrs["spatial_ref"])
                if s_attrs.get("crs_wkt"):
                    return str(s_attrs["crs_wkt"])
        return None

    def group_spatial_transform(self, group_path: str) -> tuple[Affine, tuple[int, int]] | None:
        """Retourne l'Affine (a, b, c, d, e, f) et (height, width) depuis spatial:transform / spatial:shape."""
        node = self.get_node(group_path)
        if not node:
            return None
        attrs = node.get("attributes") or {}
        st = attrs.get("spatial:transform")
        sh = attrs.get("spatial:shape")
        if isinstance(st, list) and len(st) >= 6 and isinstance(sh, list) and len(sh) >= 2:
            affine = Affine(float(st[0]), float(st[1]), float(st[2]), float(st[3]), float(st[4]), float(st[5]))
            return affine, (int(sh[0]), int(sh[1]))
        return None

    def group_bounds_wgs84(self, group_path: str) -> tuple[float, float, float, float] | None:
        crs_str = self.group_crs(group_path)
        node = self.get_node(group_path)
        if not node or not crs_str:
            return None
        attrs = node.get("attributes") or {}
        sbbox = attrs.get("spatial:bbox")
        if isinstance(sbbox, list) and len(sbbox) == 4:
            src_crs = CRS.from_user_input(crs_str)
            if src_crs.to_epsg() == 4326:
                return (float(sbbox[0]), float(sbbox[1]), float(sbbox[2]), float(sbbox[3]))
            w, s, e, n = transform_bounds(
                src_crs, "EPSG:4326", float(sbbox[0]), float(sbbox[1]), float(sbbox[2]), float(sbbox[3]), densify_pts=16
            )
            return (float(w), float(s), float(e), float(n))
        return None

    def read_2d_window(
        self,
        array_path: str,
        y0: int,
        y1: int,
        x0: int,
        x1: int,
    ) -> np.ndarray:
        """Lit uniquement la fenêtre 2D [y0:y1, x0:x1] d'un tableau Zarr v3 (sharded ou standard)."""
        norm = array_path.strip("/")
        meta = self.get_node(norm)
        if not meta or meta.get("node_type") != "array":
            raise KeyError(f"Tableau Zarr v3 introuvable : '{norm}'")

        shape = tuple(int(s) for s in meta["shape"])
        height, width = shape[-2], shape[-1]
        y0, y1 = max(0, y0), min(height, y1)
        x0, x1 = max(0, x0), min(width, x1)
        dtype = _numpy_dtype(meta["data_type"])
        fill_val = meta.get("fill_value", 0)
        if fill_val is None or fill_val == "NaN":
            fill_val = np.nan if np.issubdtype(dtype, np.floating) else 0

        out = np.full((y1 - y0, x1 - x0), fill_val, dtype=dtype)
        if y1 <= y0 or x1 <= x0:
            return out

        outer_shape = tuple(int(c) for c in meta["chunk_grid"]["configuration"]["chunk_shape"])
        ch_y, ch_x = outer_shape[-2], outer_shape[-1]
        codecs = meta.get("codecs") or []
        sharding = next((c for c in codecs if c.get("name") == "sharding_indexed"), None)

        sep = (meta.get("chunk_key_encoding") or {}).get("configuration", {}).get("separator", "/")
        cy_start, cy_end = y0 // ch_y, (y1 - 1) // ch_y
        cx_start, cx_end = x0 // ch_x, (x1 - 1) // ch_x

        with httpx.Client(timeout=self._timeout, follow_redirects=True) as client:
            for cy in range(cy_start, cy_end + 1):
                for cx in range(cx_start, cx_end + 1):
                    chunk_key = f"c{sep}{cy}{sep}{cx}" if len(shape) == 2 else f"c{sep}0{sep}{cy}{sep}{cx}"
                    chunk_url = f"{self.base_url}/{norm}/{chunk_key}"

                    # Coordonnées locales dans ce chunk/shard externe
                    local_y0 = max(0, y0 - cy * ch_y)
                    local_y1 = min(ch_y, y1 - cy * ch_y)
                    local_x0 = max(0, x0 - cx * ch_x)
                    local_x1 = min(ch_x, x1 - cx * ch_x)

                    if sharding is not None:
                        block = self._read_sharded_window(
                            client,
                            chunk_url,
                            outer_shape=(ch_y, ch_x),
                            sharding_cfg=sharding["configuration"],
                            dtype=dtype,
                            fill_val=fill_val,
                            ly0=local_y0,
                            ly1=local_y1,
                            lx0=local_x0,
                            lx1=local_x1,
                        )
                    else:
                        block = self._read_regular_chunk(
                            client,
                            chunk_url,
                            chunk_shape=(ch_y, ch_x),
                            codecs=codecs,
                            dtype=dtype,
                            fill_val=fill_val,
                        )[local_y0:local_y1, local_x0:local_x1]

                    dst_y0 = cy * ch_y + local_y0 - y0
                    dst_x0 = cx * ch_x + local_x0 - x0
                    out[
                        dst_y0 : dst_y0 + (local_y1 - local_y0),
                        dst_x0 : dst_x0 + (local_x1 - local_x0),
                    ] = block

        return out

    def _read_regular_chunk(
        self,
        client: httpx.Client,
        chunk_url: str,
        *,
        chunk_shape: tuple[int, int],
        codecs: list[dict[str, Any]],
        dtype: np.dtype[Any],
        fill_val: Any,
    ) -> np.ndarray:
        cache_key = f"zarr3:chunk:{chunk_url}"
        cached = self._cache.get(cache_key)
        if isinstance(cached, np.ndarray):
            return cached

        resp = client.get(chunk_url)
        if resp.status_code == 404:
            return np.full(chunk_shape, fill_val, dtype=dtype)
        resp.raise_for_status()
        arr = _decode_bytes_pipeline(resp.content, codecs, chunk_shape, dtype)
        self._cache.set(cache_key, arr, ttl_seconds=300)
        return arr

    def _read_sharded_window(
        self,
        client: httpx.Client,
        shard_url: str,
        *,
        outer_shape: tuple[int, int],
        sharding_cfg: dict[str, Any],
        dtype: np.dtype[Any],
        fill_val: Any,
        ly0: int,
        ly1: int,
        lx0: int,
        lx1: int,
    ) -> np.ndarray:
        """Lit uniquement l'index de fin de shard puis les sous-chunks internes intersectants par HTTP Range."""
        inner_shape = tuple(int(s) for s in sharding_cfg["chunk_shape"])
        iny, inx = inner_shape[-2], inner_shape[-1]
        ny = math.ceil(outer_shape[0] / iny)
        nx = math.ceil(outer_shape[1] / inx)

        index_codecs = sharding_cfg.get("index_codecs") or []
        has_crc = any(c.get("name") == "crc32c" for c in index_codecs)
        index_size = ny * nx * 16 + (4 if has_crc else 0)
        index_loc = str(sharding_cfg.get("index_location", "end")).lower()

        idx_cache_key = f"zarr3:shard_idx:{shard_url}"
        index_table = self._cache.get(idx_cache_key)
        if not isinstance(index_table, np.ndarray):
            range_hdr = f"bytes=-{index_size}" if index_loc == "end" else f"bytes=0-{index_size - 1}"
            if index_loc == "end":
                head_resp = client.head(shard_url)
                if head_resp.status_code == 404:
                    return np.full((ly1 - ly0, lx1 - lx0), fill_val, dtype=dtype)
                content_len = int(head_resp.headers.get("Content-Length", "0") or 0)
                if content_len >= index_size:
                    range_hdr = f"bytes={content_len - index_size}-{content_len - 1}"
            resp = client.get(shard_url, headers={"Range": range_hdr})
            if resp.status_code == 404:
                return np.full((ly1 - ly0, lx1 - lx0), fill_val, dtype=dtype)
            if resp.status_code in (401, 403):
                raise ArcoReadError(
                    f"Accès refusé (HTTP {resp.status_code}) lors de la lecture du shard Zarr v3 "
                    f"(proxy réseau ou authentification requise sur {shard_url}).",
                    code="ZARR_ACCESS_DENIED",
                    status_code=resp.status_code,
                )
            resp.raise_for_status()
            raw_idx = resp.content
            if has_crc:
                raw_idx = raw_idx[:-4]
            index_table = np.frombuffer(raw_idx, dtype="<u8").reshape((ny, nx, 2))
            self._cache.set(idx_cache_key, index_table, ttl_seconds=600)

        inner_codecs = sharding_cfg.get("codecs") or []
        out = np.full((ly1 - ly0, lx1 - lx0), fill_val, dtype=dtype)

        iy_start, iy_end = ly0 // iny, (ly1 - 1) // iny
        ix_start, ix_end = lx0 // inx, (lx1 - 1) // inx

        for iy in range(iy_start, iy_end + 1):
            for ix in range(ix_start, ix_end + 1):
                offset = int(index_table[iy, ix, 0])
                nbytes = int(index_table[iy, ix, 1])
                if offset == 0xFFFFFFFFFFFFFFFF or nbytes == 0xFFFFFFFFFFFFFFFF or nbytes == 0:
                    continue

                sub_key = f"zarr3:sub:{shard_url}:{offset}:{nbytes}"
                sub_arr = self._cache.get(sub_key)
                if not isinstance(sub_arr, np.ndarray):
                    r = client.get(
                        shard_url,
                        headers={"Range": f"bytes={offset}-{offset + nbytes - 1}"},
                    )
                    r.raise_for_status()
                    sub_arr = _decode_bytes_pipeline(r.content, inner_codecs, (iny, inx), dtype)
                    self._cache.set(sub_key, sub_arr, ttl_seconds=300)

                sy0 = max(0, ly0 - iy * iny)
                sy1 = min(iny, ly1 - iy * iny)
                sx0 = max(0, lx0 - ix * inx)
                sx1 = min(inx, lx1 - ix * inx)

                dy0 = iy * iny + sy0 - ly0
                dx0 = ix * inx + sx0 - lx0
                out[dy0 : dy0 + (sy1 - sy0), dx0 : dx0 + (sx1 - sx0)] = sub_arr[sy0:sy1, sx0:sx1]

        return out

    def sample_point(self, array_path: str, group_path: str, lon: float, lat: float) -> float | None:
        """Lit un seul pixel d'un tableau Zarr v3 au point WGS84 (lon, lat)."""
        tr_info = self.group_spatial_transform(group_path)
        crs_str = self.group_crs(group_path)
        if not tr_info or not crs_str:
            return None
        affine, (height, width) = tr_info
        src_crs = CRS.from_user_input(crs_str)
        if src_crs.to_epsg() == 4326:
            px, py = lon, lat
        else:
            px, py = Transformer.from_crs("EPSG:4326", src_crs, always_xy=True).transform(lon, lat)

        col_f, row_f = ~affine * (px, py)
        col, row = int(math.floor(col_f)), int(math.floor(row_f))
        if col < 0 or col >= width or row < 0 or row >= height:
            return None

        val_arr = self.read_2d_window(array_path, row, row + 1, col, col + 1)
        val = float(val_arr[0, 0])
        node = self.get_node(array_path) or {}
        attrs = node.get("attributes") or {}
        fill = attrs.get("_FillValue", node.get("fill_value"))
        if (fill is not None and isinstance(fill, (int, float)) and val == float(fill)) or not math.isfinite(val):
            return None
        if isinstance(attrs.get("scale_factor"), (int, float)):
            val *= float(attrs["scale_factor"])
        if isinstance(attrs.get("add_offset"), (int, float)):
            val += float(attrs["add_offset"])
        return val


def is_zarr_v3_http_url(url: str) -> bool:
    """Indique si une URL HTTP/HTTPS pointe probablement vers un store Zarr v3 (zarr.json)."""
    return url.startswith(("http://", "https://"))
