"""Tests unitaires : cache LRU, garde SSRF, coffre credentials et moteur de rendu."""

from __future__ import annotations

import io
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from satviewer.arco.rendering import (
    ExpressionError,
    available_colormaps,
    build_colormap_lut,
    encode_terrarium_png,
    evaluate_spectral_expression,
    render_array_to_image,
)
from satviewer.config import Settings
from satviewer.infra.cache import LRUCacheStore
from satviewer.security.credentials import SessionCredentials, SessionCredentialVault
from satviewer.security.ssrf import DefaultUrlSecurityGuard, UnsafeUrlError


def test_lru_cache_eviction_and_ttl() -> None:
    cache = LRUCacheStore(max_entries=2)
    cache.set("a", 1, ttl_seconds=60)
    cache.set("b", 2, ttl_seconds=60)
    assert cache.get("a") == 1  # 'a' devient le plus récent
    cache.set("c", 3, ttl_seconds=60)  # évince 'b'
    assert cache.get("b") is None
    assert cache.get("a") == 1
    assert cache.get("c") == 3

    cache.set("ephemeral", 99, ttl_seconds=1)
    assert cache.get("ephemeral") == 99
    stats = cache.stats()
    assert stats["hits"] >= 4
    assert stats["misses"] >= 1

    # TTL <= 0 supprime l'entrée
    cache.set("ephemeral", 99, ttl_seconds=0)
    assert cache.get("ephemeral") is None


def test_ssrf_guard_blocks_internal_and_allows_public(tmp_path: Path) -> None:
    guard = DefaultUrlSecurityGuard(
        allow_http=True,
        allow_private_urls=False,
        allowed_local_roots=[str(tmp_path)],
        resolve_dns=False,
    )

    assert guard.validate_remote_url("https://earth-search.aws.element84.com/v1").startswith("https://")
    assert guard.validate_remote_url("s3://sentinel-cogs/tile.tif").startswith("s3://")

    local_ok = tmp_path / "ok.tif"
    local_ok.write_bytes(b"test")
    assert guard.validate_remote_url(str(local_ok)) == str(local_ok.resolve())

    for forbidden in (
        "",
        "ftp://example.com/file.tif",
        "http://127.0.0.1:8000/secret",
        "http://localhost/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/internal",
        "http://192.168.1.10/cog.tif",
        "file:///etc/passwd",
    ):
        with pytest.raises(UnsafeUrlError):
            guard.validate_remote_url(forbidden)


def test_credential_vault_isolates_secrets_and_merges_env() -> None:
    cache = LRUCacheStore(max_entries=16)
    settings = Settings(pc_subscription_key="env-pc-secret")
    vault = SessionCredentialVault(cache=cache, settings=settings)

    status_before = vault.status(None)
    assert status_before.planetary_computer is True
    assert status_before.cdse is False
    assert status_before.has_session is False

    token = vault.store(SessionCredentials(cdse_access_token="session-cdse-secret"))
    merged = vault.get(token)
    assert merged.pc_subscription_key == "env-pc-secret"
    assert merged.cdse_access_token == "session-cdse-secret"
    assert "session-cdse-secret" not in repr(merged)

    status_after = vault.status(token)
    assert status_after.cdse is True
    assert status_after.has_session is True

    vault.revoke(token)
    assert vault.status(token).cdse is False
    assert vault.status(token).has_session is False


def test_spectral_expression_safe_eval_and_injection_rejection() -> None:
    nir = np.array([[3000.0, 0.0]], dtype=np.float32)
    red = np.array([[1000.0, 0.0]], dtype=np.float32)
    ndvi = evaluate_spectral_expression("(nir - red) / (nir + red)", {"nir": nir, "red": red})
    assert np.isclose(ndvi[0, 0], 0.5)
    assert np.isnan(ndvi[0, 1])  # division par zéro gérée en NaN

    green = np.array([[4500.0]], dtype=np.float32)
    swir16 = np.array([[500.0]], dtype=np.float32)
    ndsi = evaluate_spectral_expression("(green - swir16) / (green + swir16)", {"green": green, "swir16": swir16})
    assert np.isclose(ndsi[0, 0], 0.8)

    for malicious in (
        "__import__('os').system('echo hacked')",
        "open('/etc/passwd')",
        "unknown_band + 1",
        "",
    ):
        with pytest.raises(ExpressionError):
            evaluate_spectral_expression(malicious, {"nir": nir, "red": red})


def test_colormaps_and_alpha_nodata_rendering() -> None:
    cmaps = available_colormaps()
    assert len(cmaps) >= 10
    assert "viridis" in cmaps and "terrain" in cmaps and "rdylgn" in cmaps

    lut = build_colormap_lut("terrain")
    assert lut.shape == (256, 3)

    arr = np.array([[[0.0, 0.5], [1.0, np.nan]]], dtype=np.float32)
    mask = np.array([[True, True], [False, True]])
    png_bytes, media_type = render_array_to_image(arr, mask, colormap="viridis", rescale=[(0.0, 1.0)])
    assert media_type == "image/png"

    img = Image.open(io.BytesIO(png_bytes))
    rgba = np.asarray(img)
    assert rgba.shape == (2, 2, 4)
    assert rgba[0, 0, 3] == 255  # valide
    assert rgba[1, 0, 3] == 0  # masqué nodata -> transparent
    assert rgba[1, 1, 3] == 0  # NaN -> transparent


def test_terrarium_encoding_roundtrip_precision() -> None:
    elevations = np.array([[-420.5, 0.0], [1234.75, 4808.25]], dtype=np.float32)
    mask = np.ones_like(elevations, dtype=bool)
    png_bytes, media_type = encode_terrarium_png(elevations, mask)
    assert media_type == "image/png"

    rgb = np.asarray(Image.open(io.BytesIO(png_bytes)), dtype=np.float64)
    decoded = (rgb[:, :, 0] * 256.0 + rgb[:, :, 1] + rgb[:, :, 2] / 256.0) - 32768.0
    assert np.allclose(decoded, elevations, atol=0.01)


def test_lru_cache_short_ttl_expiry() -> None:
    cache = LRUCacheStore(max_entries=4)
    cache.set("k", "v", ttl_seconds=1)
    assert cache.get("k") == "v"
    # Simule une expiration en manipulant directement expires_at
    cache._entries["k"].expires_at = time.monotonic() - 1.0
    assert cache.get("k") is None
