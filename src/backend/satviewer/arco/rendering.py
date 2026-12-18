"""Pipeline de rendu unifié pour rasters ARCO : palettes, expressions, PNG/WebP et Terrarium 3D."""

from __future__ import annotations

import ast
import io
import operator
from collections.abc import Callable
from typing import Any

import numpy as np
from PIL import Image


class ExpressionError(ValueError):
    """Exception levée lorsqu'une expression spectrale est invalide ou dangereuse."""


# Palettes scientifiques définies par des points de contrôle RGB interpolés linéairement en LUT 256x3.
_COLORMAP_STOPS: dict[str, list[tuple[float, tuple[int, int, int]]]] = {
    "viridis": [
        (0.0, (68, 1, 84)),
        (0.25, (59, 82, 139)),
        (0.5, (33, 145, 140)),
        (0.75, (94, 201, 98)),
        (1.0, (253, 231, 37)),
    ],
    "plasma": [
        (0.0, (13, 8, 135)),
        (0.25, (126, 3, 168)),
        (0.5, (204, 71, 120)),
        (0.75, (248, 149, 64)),
        (1.0, (240, 249, 33)),
    ],
    "inferno": [
        (0.0, (0, 0, 4)),
        (0.25, (87, 16, 110)),
        (0.5, (188, 55, 84)),
        (0.75, (249, 142, 9)),
        (1.0, (252, 255, 164)),
    ],
    "magma": [
        (0.0, (0, 0, 4)),
        (0.25, (81, 18, 124)),
        (0.5, (183, 55, 121)),
        (0.75, (252, 137, 97)),
        (1.0, (252, 253, 191)),
    ],
    "terrain": [
        (0.0, (51, 51, 153)),
        (0.15, (0, 152, 254)),
        (0.25, (0, 202, 105)),
        (0.50, (254, 254, 152)),
        (0.75, (169, 126, 86)),
        (0.90, (138, 108, 92)),
        (1.0, (255, 255, 255)),
    ],
    "rdylgn": [
        (0.0, (165, 0, 38)),
        (0.25, (244, 109, 67)),
        (0.5, (255, 255, 191)),
        (0.75, (102, 189, 99)),
        (1.0, (0, 104, 55)),
    ],
    "coolwarm": [
        (0.0, (59, 76, 192)),
        (0.25, (124, 159, 249)),
        (0.5, (221, 221, 221)),
        (0.75, (241, 141, 111)),
        (1.0, (180, 4, 38)),
    ],
    "blues": [
        (0.0, (247, 251, 255)),
        (0.33, (158, 202, 225)),
        (0.66, (49, 130, 189)),
        (1.0, (8, 48, 107)),
    ],
    "greys": [
        (0.0, (0, 0, 0)),
        (1.0, (255, 255, 255)),
    ],
    "turbo": [
        (0.0, (48, 18, 59)),
        (0.25, (40, 188, 235)),
        (0.5, (164, 252, 60)),
        (0.75, (251, 126, 33)),
        (1.0, (122, 4, 3)),
    ],
    "spectral": [
        (0.0, (158, 1, 66)),
        (0.25, (244, 109, 67)),
        (0.5, (255, 255, 191)),
        (0.75, (102, 194, 165)),
        (1.0, (94, 79, 162)),
    ],
    "ylgn": [
        (0.0, (255, 255, 229)),
        (0.35, (194, 230, 153)),
        (0.7, (49, 163, 84)),
        (1.0, (0, 69, 41)),
    ],
}


def available_colormaps() -> list[str]:
    """Retourne la liste des palettes scientifiques disponibles."""
    return sorted(_COLORMAP_STOPS.keys())


def build_colormap_lut(name: str) -> np.ndarray:
    """Construit une table de correspondance uint8 (256, 3) pour la palette demandée."""
    key = name.lower().strip()
    stops = _COLORMAP_STOPS.get(key)
    if stops is None:
        raise ValueError(f"Palette inconnue : '{name}'. Disponibles : {', '.join(available_colormaps())}")

    xs = np.array([s[0] for s in stops], dtype=np.float32) * 255.0
    grid = np.arange(256, dtype=np.float32)
    lut = np.zeros((256, 3), dtype=np.uint8)
    for channel in range(3):
        ys = np.array([s[1][channel] for s in stops], dtype=np.float32)
        lut[:, channel] = np.clip(np.round(np.interp(grid, xs, ys)), 0, 255).astype(np.uint8)
    return lut


_SAFE_BINOPS: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: lambda a, b: np.where(np.abs(b) > 1e-12, a / b, np.nan),
    ast.Pow: operator.pow,
}

_SAFE_UNARYOPS: dict[type[ast.unaryop], Callable[[Any], Any]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def evaluate_spectral_expression(
    expression: str,
    variables: dict[str, np.ndarray],
) -> np.ndarray:
    """Évalue de façon sûre (AST restreint) une expression spectrale comme '(nir - red) / (nir + red)'.

    Args:
        expression: Expression arithmétique utilisant les noms présents dans ``variables``.
        variables: Dictionnaire associant nom de bande/variable et tableau NumPy float32.

    Returns:
        Tableau NumPy float32 résultant de l'évaluation.

    Raises:
        ExpressionError: Si la syntaxe ou un opérateur/nom est non autorisé.
    """
    cleaned = expression.strip()
    if not cleaned:
        raise ExpressionError("Expression spectrale vide.")

    try:
        tree = ast.parse(cleaned, mode="eval")
    except SyntaxError as exc:
        raise ExpressionError(f"Syntaxe d'expression invalide : {exc}") from exc

    lowered_vars = {k.lower(): v.astype(np.float32, copy=False) for k, v in variables.items()}

    def _eval_node(node: ast.AST) -> Any:
        if isinstance(node, ast.Expression):
            return _eval_node(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return np.float32(node.value)
        if isinstance(node, ast.Name):
            key = node.id.lower()
            if key not in lowered_vars:
                raise ExpressionError(
                    f"Variable inconnue '{node.id}' dans l'expression. Disponibles : {list(variables.keys())}"
                )
            return lowered_vars[key]
        if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_BINOPS:
            return _SAFE_BINOPS[type(node.op)](_eval_node(node.left), _eval_node(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _SAFE_UNARYOPS:
            return _SAFE_UNARYOPS[type(node.op)](_eval_node(node.operand))
        raise ExpressionError(f"Construction non autorisée dans l'expression : {type(node).__name__}")

    with np.errstate(divide="ignore", invalid="ignore"):
        result = _eval_node(tree)
    return np.asarray(result, dtype=np.float32)


def _rescale_band(band: np.ndarray, mask: np.ndarray, bounds: tuple[float, float] | None) -> np.ndarray:
    """Normalise une bande float/int vers uint8 [0..255] en ignorant les pixels masqués."""
    valid = mask & np.isfinite(band)
    if bounds is not None:
        vmin, vmax = float(bounds[0]), float(bounds[1])
    elif np.any(valid):
        if band.dtype == np.uint8:
            vmin, vmax = 0.0, 255.0
        else:
            p2, p98 = np.percentile(band[valid], [2, 98])
            vmin, vmax = float(p2), float(p98)
            if vmax <= vmin:
                vmin, vmax = float(np.min(band[valid])), float(np.max(band[valid]))
    else:
        return np.zeros(band.shape, dtype=np.uint8)

    if vmax <= vmin:
        return np.zeros(band.shape, dtype=np.uint8)

    scaled = np.where(valid, (band.astype(np.float32, copy=False) - vmin) / (vmax - vmin), 0.0)
    out = np.clip(np.round(scaled * 255.0), 0, 255).astype(np.uint8)
    out[~valid] = 0
    return np.asarray(out, dtype=np.uint8)


def render_array_to_image(
    data: np.ndarray,
    mask: np.ndarray,
    *,
    colormap: str | None = None,
    rescale: list[tuple[float, float]] | None = None,
    output_format: str = "png",
) -> tuple[bytes, str]:
    """Transforme un tableau (C, H, W) + masque booléen (H, W) en PNG ou WebP RGBA.

    Les pixels masqués (`mask == False`) ou `NaN` deviennent totalement transparents (`alpha = 0`).
    """
    if data.ndim == 2:
        data = data[np.newaxis, :, :]
    bands_count, height, width = data.shape
    valid_mask = mask.astype(bool)

    if bands_count == 1:
        bounds = rescale[0] if rescale else None
        norm = _rescale_band(data[0], valid_mask, bounds)
        if colormap:
            lut = build_colormap_lut(colormap)
            rgb = lut[norm]
        else:
            rgb = np.stack([norm, norm, norm], axis=-1)
        alpha = np.where(valid_mask & np.isfinite(data[0]), 255, 0).astype(np.uint8)
        rgba = np.dstack([rgb, alpha])
    else:
        channels = min(3, bands_count)
        rgb = np.zeros((height, width, 3), dtype=np.uint8)
        combined_valid = valid_mask.copy()
        for idx in range(channels):
            b_bounds = (
                rescale[idx]
                if rescale and idx < len(rescale)
                else (rescale[0] if rescale and len(rescale) == 1 else None)
            )
            rgb[:, :, idx] = _rescale_band(data[idx], valid_mask, b_bounds)
            combined_valid &= np.isfinite(data[idx])
        if channels == 2:
            rgb[:, :, 2] = rgb[:, :, 1]
        alpha = np.where(combined_valid, 255, 0).astype(np.uint8)
        rgba = np.dstack([rgb, alpha])

    img = Image.fromarray(rgba, mode="RGBA")
    buf = io.BytesIO()
    fmt = output_format.lower()
    if fmt == "webp":
        img.save(buf, format="WEBP", quality=85, method=2)
        return buf.getvalue(), "image/webp"
    img.save(buf, format="PNG", compress_level=1)
    return buf.getvalue(), "image/png"


def encode_terrarium_png(elevation: np.ndarray, mask: np.ndarray | None = None) -> tuple[bytes, str]:
    """Encode une matrice d'altitude (en mètres) en tuile PNG RGB Mapzen Terrarium pour MapLibre 3D.

    Formule standard Terrarium : ``elevation = (R * 256 + G + B / 256) - 32768``.
    """
    elev = np.asarray(elevation, dtype=np.float64)
    if elev.ndim == 3:
        elev = elev[0]

    valid = np.isfinite(elev)
    if mask is not None:
        valid &= mask.astype(bool)

    clean = np.where(valid, elev, 0.0)
    shifted = np.clip(clean + 32768.0, 0.0, 65535.996)

    red = np.floor(shifted / 256.0).astype(np.uint8)
    green = np.floor(shifted % 256.0).astype(np.uint8)
    blue = np.floor((shifted - np.floor(shifted)) * 256.0).astype(np.uint8)

    rgb = np.stack([red, green, blue], axis=-1)
    img = Image.fromarray(rgb, mode="RGB")
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=1)
    return buf.getvalue(), "image/png"
