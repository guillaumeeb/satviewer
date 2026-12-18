"""Routes HTTP exposant les fonds cartographiques, palettes et exemples de référence."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from satviewer.arco.rendering import available_colormaps
from satviewer.config import (
    DEFAULT_BASEMAPS,
    DEFAULT_EXAMPLES,
    BasemapConfig,
    ExamplePresetConfig,
)

router = APIRouter(prefix="/api/v1/presets", tags=["Presets & Basemaps"])


class PresetsResponse(BaseModel):
    """Configuration initiale envoyée au frontend au démarrage."""

    basemaps: list[BasemapConfig]
    examples: list[ExamplePresetConfig]
    colormaps: list[str]
    spectral_presets: list[dict[str, Any]]


SPECTRAL_PRESETS: list[dict[str, Any]] = [
    {
        "id": "visual",
        "label": "Vraies couleurs (Visual / RGB)",
        "assets": ["visual"],
        "expression": None,
        "colormap": None,
        "rescale": None,
    },
    {
        "id": "rgb-bands",
        "label": "RGB Bandes (Red / Green / Blue)",
        "assets": ["red", "green", "blue"],
        "expression": None,
        "colormap": None,
        "rescale": [[0, 3000], [0, 3000], [0, 3000]],
    },
    {
        "id": "false-color-nir",
        "label": "Fausses couleurs Infrarouge (NIR / Red / Green)",
        "assets": ["nir", "red", "green"],
        "expression": None,
        "colormap": None,
        "rescale": [[0, 4000], [0, 3000], [0, 3000]],
    },
    {
        "id": "ndvi",
        "label": "NDVI (Végétation)",
        "assets": ["nir", "red"],
        "expression": "(nir - red) / (nir + red)",
        "colormap": "rdylgn",
        "rescale": [[-0.2, 0.9]],
    },
    {
        "id": "ndwi",
        "label": "NDWI (Eau)",
        "assets": ["green", "nir"],
        "expression": "(green - nir) / (green + nir)",
        "colormap": "coolwarm",
        "rescale": [[-0.6, 0.6]],
    },
    {
        "id": "ndsi",
        "label": "NDSI — Indice Neige (Green / SWIR1)",
        "assets": ["green", "swir16"],
        "expression": "(green - swir16) / (green + swir16)",
        "colormap": "coolwarm",
        "rescale": [[-0.6, 0.9]],
    },
    {
        "id": "false-color-snow-cloud",
        "label": "Fausses couleurs Neige / Nuages (Red / Green / SWIR1)",
        "assets": ["red", "green", "swir16"],
        "expression": None,
        "colormap": None,
        "rescale": [[0, 4500], [0, 4500], [0, 4500]],
    },
    {
        "id": "false-color-swir-snow",
        "label": "Fausses couleurs SWIR Neige & Végétation (SWIR1 / NIR / Red)",
        "assets": ["swir16", "nir", "red"],
        "expression": None,
        "colormap": None,
        "rescale": [[0, 4500], [0, 4500], [0, 4500]],
    },
    {
        "id": "false-color-swir2",
        "label": "Fausses couleurs SWIR2 (SWIR2 / NIR / Red)",
        "assets": ["swir22", "nir", "red"],
        "expression": None,
        "colormap": None,
        "rescale": [[0, 4500], [0, 4500], [0, 4500]],
    },
]


@router.get("", response_model=PresetsResponse)
async def get_presets() -> PresetsResponse:
    """Retourne les fonds de carte, exemples pré-configurés SC-01..05, palettes et presets spectraux."""
    return PresetsResponse(
        basemaps=DEFAULT_BASEMAPS,
        examples=DEFAULT_EXAMPLES,
        colormaps=available_colormaps(),
        spectral_presets=SPECTRAL_PRESETS,
    )
