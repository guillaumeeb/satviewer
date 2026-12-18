"""Modèles de données pour le domaine ARCO (COG, Zarr/GeoZarr, GeoParquet)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class RasterMetadata(BaseModel):
    """Métadonnées géospatiales et structure d'overviews d'un raster ARCO."""

    source_url: str
    format: str  # "cog" | "zarr" | "geozarr"
    bounds_wgs84: tuple[float, float, float, float]
    crs: str
    width: int
    height: int
    bands: list[str]
    dtype: str
    nodata: float | int | None = None
    overviews: list[int | str] = Field(default_factory=list)
    minzoom: int
    maxzoom: int
    has_overviews: bool
    recommended_rescale: tuple[float, float] | None = None


class TileRenderParams(BaseModel):
    """Paramètres de rendu d'une tuile raster (COG, Zarr ou Mosaïque)."""

    assets: list[str] | None = None
    bands: list[int] | None = None
    expression: str | None = None
    colormap: str | None = None
    rescale: list[tuple[float, float]] | None = None
    resampling: str = "bilinear"
    nodata: float | None = None
    tile_size: int = Field(default=256, ge=64, le=512)
    output_format: str = "png"  # "png" | "webp" | "terrarium"
    group: str | None = None
    variables: list[str] | None = None
    dim_selection: dict[str, int | str] = Field(default_factory=dict)


class TileResult(BaseModel):
    """Résultat binaire d'une tuile raster prête à être renvoyée en HTTP."""

    content: bytes
    media_type: str
    overview_level: str | None = None
    upstream_ms: float = 0.0
    cache_status: str = "MISS"


class PointQueryResult(BaseModel):
    """Résultat d'une interrogation ponctuelle (lon, lat) sur une source ARCO."""

    lon: float
    lat: float
    values: dict[str, float | None]
    unit: str | None = None
    source_format: str


class ZarrVariableNode(BaseModel):
    """Variable affichable détectée dans un store Zarr / GeoZarr."""

    path: str
    name: str
    group: str
    shape: list[int]
    dims: list[str]
    dtype: str
    spatial_dims: tuple[str, str] | None = None
    non_spatial_dims: dict[str, int] = Field(default_factory=dict)
    resolution_levels: list[str] = Field(default_factory=list)
    crs: str | None = None
    bounds_wgs84: tuple[float, float, float, float] | None = None


class ZarrGroupNode(BaseModel):
    """Nœud de groupe dans l'arborescence d'un store Zarr."""

    path: str
    name: str
    variables: list[ZarrVariableNode] = Field(default_factory=list)
    subgroups: list[ZarrGroupNode] = Field(default_factory=list)


class ZarrTree(BaseModel):
    """Résultat complet de l'introspection d'un store Zarr / GeoZarr / EOPF."""

    source_url: str
    zarr_version: int
    is_eopf: bool = False
    is_geozarr: bool = False
    crs: str | None = None
    bounds_wgs84: tuple[float, float, float, float] | None = None
    multiscale_levels: list[str] = Field(default_factory=list)
    minzoom: int = 0
    maxzoom: int = 16
    root: ZarrGroupNode
    flat_variables: list[ZarrVariableNode] = Field(default_factory=list)


class VectorColumnSchema(BaseModel):
    """Description d'une colonne attributaire d'un jeu GeoParquet."""

    name: str
    arrow_type: str
    is_numeric: bool = False
    sample_min: float | None = None
    sample_max: float | None = None
    sample_values: list[Any] = Field(default_factory=list)


class VectorMetadata(BaseModel):
    """Métadonnées d'un fichier GeoParquet distant."""

    source_url: str
    geometry_column: str
    geometry_types: list[str] = Field(default_factory=list)
    crs: str = "EPSG:4326"
    bounds_wgs84: tuple[float, float, float, float] | None = None
    num_rows: int
    num_row_groups: int
    has_bbox_column: bool = False
    columns: list[VectorColumnSchema] = Field(default_factory=list)
