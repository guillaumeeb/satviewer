"""Conteneur de dépendances et injection FastAPI des services métiers."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Header, Request

from satviewer.arco.cog import CogReader
from satviewer.arco.geoparquet import GeoParquetReader
from satviewer.arco.osm_buildings import OsmBuildingsService
from satviewer.arco.zarr_reader import ZarrReader
from satviewer.catalogs.connectors import CatalogRegistry
from satviewer.config import Settings
from satviewer.infra.cache import CacheStore, LRUCacheStore
from satviewer.mosaics.service import MosaicService
from satviewer.security.credentials import SessionCredentials, SessionCredentialVault
from satviewer.security.ssrf import DefaultUrlSecurityGuard, UrlSecurityGuard


@dataclass
class AppServices:
    """Agrège les instances de services configurées pour la durée de vie de l'application."""

    settings: Settings
    tile_cache: CacheStore
    meta_cache: CacheStore
    security_guard: UrlSecurityGuard
    vault: SessionCredentialVault
    catalogs: CatalogRegistry
    cog_reader: CogReader
    zarr_reader: ZarrReader
    geoparquet_reader: GeoParquetReader
    osm_buildings: OsmBuildingsService
    mosaics: MosaicService


def build_services(settings: Settings) -> AppServices:
    """Assemble le graphe acyclique des services métiers."""
    tile_cache = LRUCacheStore(max_entries=settings.tile_cache_max_entries)
    meta_cache = LRUCacheStore(max_entries=settings.metadata_cache_max_entries)
    security_guard = DefaultUrlSecurityGuard(
        allow_http=settings.allow_http_urls,
        allow_private_urls=settings.allow_private_urls,
        allowed_local_roots=settings.allowed_local_roots,
    )
    vault = SessionCredentialVault(cache=meta_cache, settings=settings)
    catalogs = CatalogRegistry(
        settings=settings,
        cache=meta_cache,
        security_guard=security_guard,
    )
    cog_reader = CogReader(
        cache=tile_cache,
        security_guard=security_guard,
        settings=settings,
    )
    zarr_reader = ZarrReader(
        cache=tile_cache,
        security_guard=security_guard,
        settings=settings,
    )
    geoparquet_reader = GeoParquetReader(
        cache=meta_cache,
        security_guard=security_guard,
        settings=settings,
    )
    osm_buildings = OsmBuildingsService(
        cache=meta_cache,
        geoparquet_reader=geoparquet_reader,
        settings=settings,
    )
    mosaics = MosaicService(
        cache=tile_cache,
        cog_reader=cog_reader,
        catalog_registry=catalogs,
        settings=settings,
    )
    return AppServices(
        settings=settings,
        tile_cache=tile_cache,
        meta_cache=meta_cache,
        security_guard=security_guard,
        vault=vault,
        catalogs=catalogs,
        cog_reader=cog_reader,
        zarr_reader=zarr_reader,
        geoparquet_reader=geoparquet_reader,
        osm_buildings=osm_buildings,
        mosaics=mosaics,
    )


def get_services(request: Request) -> AppServices:
    """Dépendance FastAPI récupérant le conteneur AppServices monté sur app.state."""
    services: AppServices = request.app.state.services
    return services


def get_session_credentials(
    request: Request,
    x_session_token: str | None = Header(default=None, alias="X-Session-Token"),
) -> SessionCredentials:
    """Dépendance FastAPI résolvant les credentials fusionnés (.env + session optionnelle)."""
    services = get_services(request)
    return services.vault.get(x_session_token)
