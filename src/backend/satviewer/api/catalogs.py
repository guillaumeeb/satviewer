"""Routes HTTP pour la découverte, la recherche STAC et la signature d'assets."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from satviewer.api.dependencies import AppServices, get_services, get_session_credentials
from satviewer.catalogs.models import (
    CatalogInfo,
    CollectionSummary,
    StacItemSummary,
    StacSearchRequest,
    StacSearchResult,
)
from satviewer.security.credentials import SessionCredentials

router = APIRouter(prefix="/api/v1/catalogs", tags=["STAC Catalogs"])


class InspectCatalogRequest(BaseModel):
    """Corps de requête pour valider un catalogue STAC personnalisé."""

    url: str


class SignUrlResponse(BaseModel):
    """URL d'asset résolue/signée pour lecture directe ou backend."""

    href: str
    signed_href: str


@router.get("", response_model=list[CatalogInfo])
async def list_catalogs(services: AppServices = Depends(get_services)) -> list[CatalogInfo]:
    """Liste les catalogues STAC pré-configurés."""
    return services.catalogs.list_catalogs()


@router.post("/inspect", response_model=CatalogInfo)
async def inspect_catalog(
    payload: InspectCatalogRequest,
    services: AppServices = Depends(get_services),
    credentials: SessionCredentials = Depends(get_session_credentials),
) -> CatalogInfo:
    """Valide et inspecte les capacités (/conformance) d'un catalogue STAC personnalisé."""
    return await services.catalogs.inspect_custom_catalog(payload.url, credentials=credentials)


@router.get("/{catalog_id}/collections", response_model=list[CollectionSummary])
async def list_collections(
    catalog_id: str,
    catalog_url: str | None = Query(default=None),
    services: AppServices = Depends(get_services),
    credentials: SessionCredentials = Depends(get_session_credentials),
) -> list[CollectionSummary]:
    """Liste les collections d'un catalogue STAC."""
    connector = services.catalogs.get_connector(catalog_id, catalog_url=catalog_url)
    return await connector.get_collections(credentials=credentials)


@router.post("/search", response_model=StacSearchResult)
async def search_catalog(
    query: StacSearchRequest,
    services: AppServices = Depends(get_services),
    credentials: SessionCredentials = Depends(get_session_credentials),
) -> StacSearchResult:
    """Exécute une recherche STAC unifiée (bbox, dates, collections, nuages, CQL2)."""
    connector = services.catalogs.get_connector(query.catalog_id, catalog_url=query.catalog_url)
    return await connector.search(query, credentials=credentials)


@router.get("/item", response_model=StacItemSummary)
async def get_item(
    catalog_id: str | None = Query(default=None),
    collection_id: str | None = Query(default=None),
    item_id: str | None = Query(default=None),
    url: str | None = Query(default=None),
    catalog_url: str | None = Query(default=None),
    services: AppServices = Depends(get_services),
    credentials: SessionCredentials = Depends(get_session_credentials),
) -> StacItemSummary:
    """Charge un item STAC précis par identifiants ou directement par URL JSON."""
    if url:
        return await services.catalogs.load_item_from_url(url, credentials=credentials)
    if not (catalog_id and collection_id and item_id):
        raise ValueError("Spécifiez soit 'url', soit 'catalog_id' + 'collection_id' + 'item_id'.")
    connector = services.catalogs.get_connector(catalog_id, catalog_url=catalog_url)
    return await connector.get_item(collection_id, item_id, credentials=credentials)


@router.get("/sign", response_model=SignUrlResponse)
async def sign_asset(
    href: str = Query(...),
    catalog_id: str | None = Query(default=None),
    services: AppServices = Depends(get_services),
    credentials: SessionCredentials = Depends(get_session_credentials),
) -> SignUrlResponse:
    """Signe une URL d'asset (ex. Planetary Computer SAS) afin de permettre la lecture directe navigateur."""
    signed = await services.catalogs.sign_if_needed(
        href,
        catalog_id=catalog_id,
        credentials=credentials,
    )
    return SignUrlResponse(href=href, signed_href=signed)
