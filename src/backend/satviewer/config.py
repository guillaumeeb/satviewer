"""Configuration centrale de l'application SatViewer."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class DefaultCatalogConfig(BaseModel):
    """Définition d'un catalogue STAC pré-configuré."""

    id: str
    title: str
    url: str
    kind: str = "api"
    provider: str = "generic"
    requires_auth: bool = False
    description: str = ""
    direct_browser_cors: bool = True


class BasemapConfig(BaseModel):
    """Définition d'un fond cartographique proposé dans le portail."""

    id: str
    name: str
    category: str
    tiles: list[str]
    attribution: str
    maxzoom: int = 19
    tile_size: int = 256


class ExamplePresetConfig(BaseModel):
    """Scénario de démonstration pré-configuré (SC-01 à SC-05)."""

    id: str
    title: str
    scenario: str
    description: str
    layer_kind: str
    catalog_id: str | None = None
    collection_id: str | None = None
    center: tuple[float, float]
    zoom: float
    pitch: float = 0.0
    bearing: float = 0.0
    enable_3d: bool = False
    exaggeration: float = 1.5
    config: dict[str, Any] = Field(default_factory=dict)


DEFAULT_CATALOGS: list[DefaultCatalogConfig] = [
    DefaultCatalogConfig(
        id="earth-search",
        title="AWS Element84 Earth Search v1",
        url="https://earth-search.aws.element84.com/v1",
        kind="api",
        provider="earth-search",
        requires_auth=False,
        description="Catalogue public AWS (Sentinel-2 L2A COG, Copernicus DEM GLO-30, Landsat).",
        direct_browser_cors=True,
    ),
    DefaultCatalogConfig(
        id="planetary-computer",
        title="Microsoft Planetary Computer",
        url="https://planetarycomputer.microsoft.com/api/stac/v1",
        kind="api",
        provider="planetary-computer",
        requires_auth=False,
        description="Catalogue Microsoft avec signature SAS publique automatique (Sentinel-2, DEM, Zarr, GeoParquet).",
        direct_browser_cors=True,
    ),
    DefaultCatalogConfig(
        id="cdse",
        title="Copernicus Data Space Ecosystem (CDSE)",
        url="https://catalogue.dataspace.copernicus.eu/stac",
        kind="api",
        provider="cdse",
        requires_auth=False,
        description="Catalogue STAC officiel Copernicus (accès métadonnées public, credentials OAuth2/S3 optionnels).",
        direct_browser_cors=False,
    ),
    DefaultCatalogConfig(
        id="eopf-samples",
        title="Copernicus EOPF Zarr Samples",
        url="https://stac.core.eopf.eodc.eu",
        kind="api",
        provider="eopf",
        requires_auth=False,
        description="Catalogue public des échantillons Copernicus EOPF au format Zarr / GeoZarr.",
        direct_browser_cors=True,
    ),
]


DEFAULT_BASEMAPS: list[BasemapConfig] = [
    BasemapConfig(
        id="osm",
        name="OpenStreetMap",
        category="standard",
        tiles=["https://tile.openstreetmap.org/{z}/{x}/{y}.png"],
        attribution="&copy; OpenStreetMap contributors",
        maxzoom=19,
    ),
    BasemapConfig(
        id="esri-imagery",
        name="Imagerie Satellite (Esri)",
        category="satellite",
        tiles=[
            "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"
        ],
        attribution="Tiles &copy; Esri &mdash; Source: Esri, Maxar, Earthstar Geographics",
        maxzoom=18,
    ),
    BasemapConfig(
        id="opentopomap",
        name="Topographique (OpenTopoMap)",
        category="topo",
        tiles=["https://a.tile.opentopomap.org/{z}/{x}/{y}.png"],
        attribution="&copy; OpenStreetMap contributors, SRTM | &copy; OpenTopoMap (CC-BY-SA)",
        maxzoom=17,
    ),
    BasemapConfig(
        id="carto-dark",
        name="Sombre (Carto Dark Matter)",
        category="dark",
        tiles=["https://a.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}.png"],
        attribution="&copy; OpenStreetMap contributors &copy; CARTO",
        maxzoom=19,
    ),
    BasemapConfig(
        id="carto-light",
        name="Clair neutre (Carto Positron)",
        category="light",
        tiles=["https://a.basemaps.cartocdn.com/light_all/{z}/{x}/{y}.png"],
        attribution="&copy; OpenStreetMap contributors &copy; CARTO",
        maxzoom=19,
    ),
]


DEFAULT_EXAMPLES: list[ExamplePresetConfig] = [
    ExamplePresetConfig(
        id="sc01-sentinel2-cog",
        title="SC-01 — Sentinel-2 L2A (COG · Tuile Toulouse 31TCJ)",
        scenario="SC-01",
        description="Scène Sentinel-2 L2A COG (Element84 Earth Search) sur la tuile MGRS 31TCJ couvrant Toulouse, avec gestion des overviews et bascule RGB/NDVI/NDSI.",
        layer_kind="cog",
        catalog_id="earth-search",
        collection_id="sentinel-2-l2a",
        center=(1.444, 43.604),
        zoom=10.5,
        config={
            "bbox": [1.40, 43.58, 1.48, 43.63],
            "max_cloud_cover": 15,
            "preferred_assets": ["visual"],
            "rgb_assets": ["red", "green", "blue"],
            "ndvi_assets": ["nir", "red"],
            "prefer_direct": True,
        },
    ),
    ExamplePresetConfig(
        id="sc02-eopf-zarr",
        title="SC-02 — Copernicus EOPF (GeoZarr v3 · Occitanie)",
        scenario="SC-02",
        description="Échantillon Sentinel-2 L2A Copernicus EOPF au-dessus de l'Occitanie au format GeoZarr v3 avec pyramide 6 niveaux (r720m à r10m) lue par HTTP Range.",
        layer_kind="zarr",
        catalog_id="eopf-samples",
        collection_id="sentinel-2-l2a-zarr3",
        center=(2.4, 43.8),
        zoom=8.5,
        config={
            "bbox": [-0.3, 42.3, 4.8, 45.0],
            "limit": 10,
            "prefer_direct": False,
        },
    ),
    ExamplePresetConfig(
        id="sc03-mnt-3d",
        title="SC-03 — MNT 3D (Alpes / Mont-Blanc)",
        scenario="SC-03",
        description="Modèle Numérique de Terrain Copernicus DEM GLO-30 en relief 3D (encodage Terrarium + hillshade + palette hypsométrique).",
        layer_kind="dem",
        catalog_id="earth-search",
        collection_id="cop-dem-glo-30",
        center=(6.865, 45.832),
        zoom=11.5,
        pitch=62.0,
        bearing=35.0,
        enable_3d=True,
        exaggeration=1.8,
        config={
            "bbox": [6.5, 45.6, 7.2, 46.1],
            "colormap": "terrain",
            "rescale": [[400, 4810]],
            "direct_global_dem": "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png",
        },
    ),
    ExamplePresetConfig(
        id="sc04-mosaic-adjacent",
        title="SC-04 — Mosaïque Sentinel-2 (Chaîne des Pyrénées · SWIR Neige)",
        scenario="SC-04",
        description="Mosaïque virtuelle couvrant l'intégralité de la chaîne des Pyrénées (Atlantique → Méditerranée) avec déduplication MGRS en composition fausses couleurs SWIR (Red / Green / SWIR1).",
        layer_kind="mosaic",
        catalog_id="earth-search",
        collection_id="sentinel-2-l2a",
        center=(0.75, 42.75),
        zoom=8.2,
        config={
            "bbox": [-1.8, 42.3, 3.3, 43.25],
            "max_cloud_cover": 25,
            "limit": 60,
            "deduplicate_mgrs": True,
            "max_per_mgrs": 1,
            "max_mosaic_items": 16,
            "sort_strategy": "cloud_asc",
            "preset": "false-color-snow-cloud",
            "assets": ["red", "green", "swir16"],
            "rescale": [[0, 3000], [0, 3000], [0, 3000]],
        },
    ),
    ExamplePresetConfig(
        id="sc05-geoparquet-vector",
        title="SC-05 — Bâtiments de Toulouse (OSM GeoParquet 3D)",
        scenario="SC-05",
        description="Bâtiments de toute l'agglomération toulousaine chargés depuis OSM / Overture Maps (GeoParquet 1.1 → GeoArrow IPC, jusqu'à 100 000 bâtiments) avec extrusion 3D.",
        layer_kind="geoparquet",
        catalog_id=None,
        collection_id=None,
        center=(1.444, 43.604),
        zoom=12.8,
        pitch=52.0,
        bearing=-18.0,
        config={
            "source": "osm-buildings",
            "city": "Toulouse",
            "bbox": [1.36, 43.54, 1.53, 43.66],
            "limit": 100000,
        },
    ),
]


def _default_frontend_dir() -> Path:
    """Résout le dossier frontend en mode éditable local ou installé dans site-packages (Docker)."""
    candidates = (
        Path(__file__).resolve().parents[2] / "frontend",
        Path.cwd() / "src" / "frontend",
        Path("/app/src/frontend"),
    )
    for candidate in candidates:
        if (candidate / "index.html").exists():
            return candidate
    return candidates[0]


class Settings(BaseSettings):
    """Paramètres d'exécution chargés depuis les variables d'environnement."""

    model_config = SettingsConfigDict(
        env_prefix="SATVIEWER_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "SatViewer Portal"
    app_version: str = "0.1.0"
    host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "INFO"

    cors_origins: list[str] = Field(default_factory=lambda: ["*"])

    http_timeout_seconds: float = 20.0
    tile_cache_max_entries: int = 512
    metadata_cache_max_entries: int = 256
    tile_cache_ttl_seconds: int = 600
    metadata_cache_ttl_seconds: int = 600
    sas_token_ttl_seconds: int = 1800
    mosaic_ttl_seconds: int = 7200
    session_ttl_seconds: int = 7200

    max_source_pixels_per_tile: int = 4_194_304  # 2048 x 2048
    max_assets_per_tile: int = 8
    max_items_per_mosaic: int = 50
    max_vector_features: int = 250_000
    max_tile_size: int = 512

    allow_http_urls: bool = True
    allow_private_urls: bool = False
    allowed_local_roots: list[str] = Field(default_factory=list)

    # Credentials serveur optionnels (jamais exposés au client)
    pc_subscription_key: str | None = None
    cdse_access_token: str | None = None
    cdse_client_id: str | None = None
    cdse_client_secret: str | None = None
    aws_access_key_id: str | None = None
    aws_secret_access_key: str | None = None
    aws_s3_endpoint: str | None = None

    frontend_dir: Path = Field(default_factory=_default_frontend_dir)


def configure_gdal_env() -> None:
    """Configure les variables d'environnement GDAL/VSICURL optimales pour les COG."""
    defaults = {
        "GDAL_HTTP_MULTIRANGE": "YES",
        "GDAL_HTTP_MERGE_CONSECUTIVE_RANGES": "YES",
        "GDAL_HTTP_MULTIPLEX": "YES",
        "GDAL_HTTP_MAX_RETRY": "2",
        "GDAL_HTTP_RETRY_DELAY": "0.5",
        "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
        "GDAL_INGESTED_BYTES_AT_OPEN": "65536",
        "GDAL_CACHEMAX": "256",
        "GDAL_BAND_BLOCK_CACHE": "HASHSET",
        "CPL_VSIL_CURL_CACHE_SIZE": "268435456",  # 256 Mo
        "VSI_CACHE": "TRUE",
        "VSI_CACHE_SIZE": "268435456",
        "GDAL_HTTP_TIMEOUT": "20",
    }
    for key, value in defaults.items():
        os.environ.setdefault(key, value)


def configure_ssl_truststore() -> None:
    """Injecte le magasin de certificats du système d'exploitation si truststore est installé."""
    try:
        import truststore

        truststore.inject_into_ssl()
    except ImportError:
        return


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Retourne l'instance singleton des paramètres applicatifs."""
    return Settings()
