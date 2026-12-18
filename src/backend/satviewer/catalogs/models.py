"""Modèles de données Pydantic pour les catalogues, collections et items STAC."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class CatalogInfo(BaseModel):
    """Métadonnées et capacités d'un catalogue STAC."""

    id: str
    title: str
    url: str
    kind: str = "api"  # "api" | "static"
    provider: str = "generic"  # "earth-search" | "planetary-computer" | "cdse" | "eopf" | "generic"
    description: str = ""
    requires_auth: bool = False
    direct_browser_cors: bool = True
    supports_search: bool = True
    supports_cql2: bool = False
    supports_sort: bool = False
    conformance: list[str] = Field(default_factory=list)


class CollectionSummary(BaseModel):
    """Résumé d'une collection STAC."""

    id: str
    title: str
    description: str = ""
    bbox: list[float] | None = None
    temporal_extent: list[str | None] | None = None
    license: str | None = None


class StacAssetSummary(BaseModel):
    """Asset d'un item STAC normalisé avec détection de format ARCO."""

    key: str
    href: str
    title: str | None = None
    media_type: str | None = None
    roles: list[str] = Field(default_factory=list)
    arco_format: str = "unknown"  # "cog" | "zarr" | "geozarr" | "geoparquet" | "thumbnail" | "metadata" | "unknown"
    direct_capable: bool = False


class StacItemSummary(BaseModel):
    """Item STAC normalisé pour l'affichage liste + emprise carte."""

    id: str
    catalog_id: str
    collection: str | None = None
    datetime: str | None = None
    bbox: list[float] | None = None
    geometry: dict[str, Any] | None = None
    cloud_cover: float | None = None
    thumbnail_url: str | None = None
    self_href: str | None = None
    properties: dict[str, Any] = Field(default_factory=dict)
    assets: dict[str, StacAssetSummary] = Field(default_factory=dict)
    available_formats: list[str] = Field(default_factory=list)


class StacSearchRequest(BaseModel):
    """Requête unifiée de recherche STAC."""

    catalog_id: str
    catalog_url: str | None = None
    collections: list[str] = Field(default_factory=list)
    bbox: tuple[float, float, float, float] | None = None
    intersects: dict[str, Any] | None = None
    datetime_range: str | None = None
    max_cloud_cover: float | None = Field(default=None, ge=0.0, le=100.0)
    cql2_filter: dict[str, Any] | None = None
    limit: int = Field(default=20, ge=1, le=100)
    next_token: str | None = None
    next_link: dict[str, Any] | None = None


class StacSearchResult(BaseModel):
    """Résultat normalisé d'une recherche STAC (liste + emprises GeoJSON)."""

    catalog_id: str
    items: list[StacItemSummary]
    number_matched: int | None = None
    number_returned: int
    next_token: str | None = None
    next_href: str | None = None
    next_link: dict[str, Any] | None = None
    feature_collection: dict[str, Any]
