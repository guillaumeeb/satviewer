"""Connecteurs STAC normalisés (Element84, Planetary Computer, CDSE/EOPF, générique)."""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any, Protocol
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpx

from satviewer.catalogs.models import (
    CatalogInfo,
    CollectionSummary,
    StacAssetSummary,
    StacItemSummary,
    StacSearchRequest,
    StacSearchResult,
)
from satviewer.config import DEFAULT_CATALOGS, DefaultCatalogConfig, Settings
from satviewer.infra.cache import CacheStore
from satviewer.infra.telemetry import record_upstream_duration, set_cache_status
from satviewer.security.credentials import SessionCredentials
from satviewer.security.ssrf import UrlSecurityGuard


class CatalogError(RuntimeError):
    """Erreur métier lors de la communication avec un catalogue STAC."""

    def __init__(self, message: str, *, code: str = "CATALOG_ERROR", status_code: int = 502) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class CatalogConnector(Protocol):
    """Contrat d'accès à un catalogue STAC (API ou statique)."""

    info: CatalogInfo

    async def inspect_capabilities(self, credentials: SessionCredentials | None = None) -> CatalogInfo:
        """Interroge la racine et /conformance du catalogue pour détecter ses capacités."""
        ...

    async def get_collections(
        self, credentials: SessionCredentials | None = None
    ) -> list[CollectionSummary]:
        """Retourne les collections disponibles dans le catalogue."""
        ...

    async def search(
        self, query: StacSearchRequest, credentials: SessionCredentials | None = None
    ) -> StacSearchResult:
        """Exécute une recherche STAC et normalise les items retournés."""
        ...

    async def get_item(
        self,
        collection_id: str,
        item_id: str,
        credentials: SessionCredentials | None = None,
    ) -> StacItemSummary:
        """Récupère un item STAC précis par collection et identifiant."""
        ...

    async def sign_asset_href(
        self, href: str, credentials: SessionCredentials | None = None
    ) -> str:
        """Signe ou résout une URL d'asset (ex. SAS Planetary Computer ou s3://)."""
        ...


def detect_arco_format(asset_key: str, asset_dict: dict[str, Any]) -> tuple[str, bool]:
    """Détecte le format ARCO d'un asset STAC et s'il est éligible à la lecture directe navigateur."""
    href = str(asset_dict.get("href", "")).lower()
    media_type = str(asset_dict.get("type", "")).lower()
    roles = [str(r).lower() for r in asset_dict.get("roles", [])]

    if "thumbnail" in roles or asset_key.lower() in {"thumbnail", "rendered_preview"}:
        return "thumbnail", True

    if "zarr" in media_type or href.endswith(".zarr") or ".zarr/" in href:
        fmt = "geozarr" if "geozarr" in media_type or "x-zarr" in media_type else "zarr"
        return fmt, href.startswith("https://")

    if "parquet" in media_type or href.endswith(".parquet") or href.endswith(".geoparquet"):
        return "geoparquet", False

    if "jp2" in media_type or href.endswith(".jp2"):
        return "jp2", False

    if (
        "cloud-optimized" in media_type
        or "geotiff" in media_type
        or href.endswith(".tif")
        or href.endswith(".tiff")
    ):
        return "cog", href.startswith("https://")

    if "metadata" in roles or media_type in {"application/json", "application/xml", "text/xml"}:
        return "metadata", True

    return "unknown", False


def normalize_stac_item(raw_item: dict[str, Any], catalog_id: str) -> StacItemSummary:
    """Normalise un dictionnaire Feature STAC brut en StacItemSummary."""
    props = dict(raw_item.get("properties") or {})
    raw_assets = raw_item.get("assets") or {}

    assets: dict[str, StacAssetSummary] = {}
    formats_seen: list[str] = []
    thumbnail_url: str | None = None

    for key, asset_val in raw_assets.items():
        if not isinstance(asset_val, dict) or not asset_val.get("href"):
            continue
        arco_fmt, direct_capable = detect_arco_format(key, asset_val)
        if arco_fmt == "thumbnail" and thumbnail_url is None:
            thumbnail_url = str(asset_val["href"])
        if arco_fmt in {"cog", "zarr", "geozarr", "geoparquet"} and arco_fmt not in formats_seen:
            formats_seen.append(arco_fmt)

        assets[key] = StacAssetSummary(
            key=key,
            href=str(asset_val["href"]),
            title=asset_val.get("title"),
            media_type=asset_val.get("type"),
            roles=list(asset_val.get("roles") or []),
            arco_format=arco_fmt,
            direct_capable=direct_capable,
        )

    self_href: str | None = None
    for link in raw_item.get("links") or []:
        if isinstance(link, dict) and link.get("rel") == "self" and link.get("href"):
            self_href = str(link["href"])
            break

    cloud_val = props.get("eo:cloud_cover")
    cloud_cover = float(cloud_val) if isinstance(cloud_val, (int, float)) else None

    dt = props.get("datetime") or props.get("start_datetime")

    return StacItemSummary(
        id=str(raw_item.get("id", "unknown")),
        catalog_id=catalog_id,
        collection=raw_item.get("collection"),
        datetime=str(dt) if dt is not None else None,
        bbox=list(raw_item["bbox"]) if isinstance(raw_item.get("bbox"), list) else None,
        geometry=raw_item.get("geometry") if isinstance(raw_item.get("geometry"), dict) else None,
        cloud_cover=cloud_cover,
        thumbnail_url=thumbnail_url,
        self_href=self_href,
        properties=props,
        assets=assets,
        available_formats=formats_seen,
    )


def _hash_payload(prefix: str, payload: Any) -> str:
    serialized = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return f"{prefix}:{hashlib.sha256(serialized).hexdigest()}"


class GenericStacConnector:
    """Connecteur générique compatible STAC API v1.0+ et catalogues statiques."""

    def __init__(
        self,
        info: CatalogInfo,
        *,
        cache: CacheStore,
        security_guard: UrlSecurityGuard,
        settings: Settings,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.info = info
        self._cache = cache
        self._guard = security_guard
        self._settings = settings
        self._external_client = http_client

    def _build_headers(self, credentials: SessionCredentials | None) -> dict[str, str]:
        headers = {"Accept": "application/geo+json, application/json"}
        if (
            self.info.provider == "cdse"
            and credentials is not None
            and credentials.cdse_access_token
        ):
            headers["Authorization"] = f"Bearer {credentials.cdse_access_token}"
        return headers

    async def _request_json(
        self,
        method: str,
        url: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        safe_url = self._guard.validate_remote_url(url)
        start = time.perf_counter()
        try:
            if self._external_client is not None:
                resp = await self._external_client.request(
                    method, safe_url, json=json_body, params=params, headers=headers
                )
            else:
                async with httpx.AsyncClient(
                    timeout=self._settings.http_timeout_seconds,
                    follow_redirects=True,
                ) as client:
                    resp = await client.request(
                        method, safe_url, json=json_body, params=params, headers=headers
                    )
        except httpx.TimeoutException as exc:
            raise CatalogError(
                f"Délai d'attente dépassé sur le catalogue '{self.info.id}'.",
                code="UPSTREAM_TIMEOUT",
                status_code=504,
            ) from exc
        except httpx.HTTPError as exc:
            raise CatalogError(
                f"Erreur réseau vers le catalogue '{self.info.id}' : {exc}",
                code="UPSTREAM_NETWORK_ERROR",
                status_code=502,
            ) from exc
        finally:
            record_upstream_duration((time.perf_counter() - start) * 1000.0)

        if resp.status_code == 401 or resp.status_code == 403:
            raise CatalogError(
                f"Authentification requise ou refusée par le catalogue '{self.info.id}' (HTTP {resp.status_code}).",
                code="AUTH_REQUIRED",
                status_code=resp.status_code,
            )
        if resp.status_code >= 400:
            raise CatalogError(
                f"Le catalogue '{self.info.id}' a renvoyé HTTP {resp.status_code}.",
                code="UPSTREAM_HTTP_ERROR",
                status_code=502 if resp.status_code >= 500 else resp.status_code,
            )

        data = resp.json()
        if not isinstance(data, dict):
            raise CatalogError(
                f"Réponse JSON inattendue du catalogue '{self.info.id}'.",
                code="INVALID_STAC_RESPONSE",
                status_code=502,
            )
        return data

    async def inspect_capabilities(
        self, credentials: SessionCredentials | None = None
    ) -> CatalogInfo:
        cache_key = f"stac:caps:{self.info.url}"
        cached = self._cache.get(cache_key)
        if isinstance(cached, CatalogInfo):
            set_cache_status("HIT")
            return cached

        root = await self._request_json(
            "GET", self.info.url, headers=self._build_headers(credentials)
        )
        conforms_to = [str(c) for c in root.get("conformsTo") or []]
        has_search_link = any(
            isinstance(link, dict) and link.get("rel") == "search"
            for link in (root.get("links") or [])
        )
        supports_search = has_search_link or any("item-search" in c for c in conforms_to)
        supports_cql2 = any("filter" in c or "cql2" in c for c in conforms_to)
        supports_sort = any("sort" in c for c in conforms_to)
        kind = "api" if (conforms_to or has_search_link) else "static"

        updated = self.info.model_copy(
            update={
                "title": str(root.get("title") or self.info.title),
                "description": str(root.get("description") or self.info.description),
                "kind": kind,
                "supports_search": supports_search,
                "supports_cql2": supports_cql2,
                "supports_sort": supports_sort,
                "conformance": conforms_to,
            }
        )
        set_cache_status("MISS")
        self._cache.set(cache_key, updated, ttl_seconds=self._settings.metadata_cache_ttl_seconds)
        return updated

    async def get_collections(
        self, credentials: SessionCredentials | None = None
    ) -> list[CollectionSummary]:
        cache_key = f"stac:collections:{self.info.url}"
        cached = self._cache.get(cache_key)
        if isinstance(cached, list):
            set_cache_status("HIT")
            return cached

        base = self.info.url.rstrip("/")
        data = await self._request_json(
            "GET",
            f"{base}/collections",
            headers=self._build_headers(credentials),
        )
        raw_collections = data.get("collections") or []
        results: list[CollectionSummary] = []
        for col in raw_collections:
            if not isinstance(col, dict) or not col.get("id"):
                continue
            extent = col.get("extent") or {}
            spatial_bboxes = (extent.get("spatial") or {}).get("bbox") or []
            temporal_intervals = (extent.get("temporal") or {}).get("interval") or []
            results.append(
                CollectionSummary(
                    id=str(col["id"]),
                    title=str(col.get("title") or col["id"]),
                    description=str(col.get("description") or ""),
                    bbox=list(spatial_bboxes[0]) if spatial_bboxes else None,
                    temporal_extent=list(temporal_intervals[0]) if temporal_intervals else None,
                    license=col.get("license"),
                )
            )

        set_cache_status("MISS")
        self._cache.set(cache_key, results, ttl_seconds=self._settings.metadata_cache_ttl_seconds)
        return results

    async def search(
        self, query: StacSearchRequest, credentials: SessionCredentials | None = None
    ) -> StacSearchResult:
        cache_key = _hash_payload(
            f"stac:search:{self.info.url}",
            query.model_dump(exclude_none=True),
        )
        cached = self._cache.get(cache_key)
        if isinstance(cached, StacSearchResult):
            set_cache_status("HIT")
            return cached

        payload: dict[str, Any] = {"limit": query.limit}
        if query.collections:
            payload["collections"] = query.collections
        if query.bbox is not None:
            payload["bbox"] = list(query.bbox)
        if query.intersects is not None:
            payload["intersects"] = query.intersects
        if query.datetime_range:
            payload["datetime"] = query.datetime_range
        if query.cql2_filter is not None:
            payload["filter-lang"] = "cql2-json"
            payload["filter"] = query.cql2_filter
        elif query.max_cloud_cover is not None:
            payload["query"] = {"eo:cloud_cover": {"lte": query.max_cloud_cover}}
        if query.next_token:
            payload["token"] = query.next_token

        base = self.info.url.rstrip("/")
        if query.next_link and query.next_link.get("href"):
            nl_method = str(query.next_link.get("method", "GET")).upper()
            nl_href = str(query.next_link["href"])
            nl_body = query.next_link.get("body")
            if nl_method == "POST":
                merged_body = (
                    {**payload, **(nl_body if isinstance(nl_body, dict) else {})}
                    if query.next_link.get("merge")
                    else (nl_body if isinstance(nl_body, dict) else payload)
                )
                raw = await self._request_json(
                    "POST",
                    nl_href,
                    json_body=merged_body,
                    headers=self._build_headers(credentials),
                )
            else:
                raw = await self._request_json(
                    "GET",
                    nl_href,
                    headers=self._build_headers(credentials),
                )
        else:
            raw = await self._request_json(
                "POST",
                f"{base}/search",
                json_body=payload,
                headers=self._build_headers(credentials),
            )
        result = self._parse_search_response(raw)
        set_cache_status("MISS")
        self._cache.set(cache_key, result, ttl_seconds=120)
        return result

    async def get_item(
        self,
        collection_id: str,
        item_id: str,
        credentials: SessionCredentials | None = None,
    ) -> StacItemSummary:
        cache_key = f"stac:item:{self.info.url}:{collection_id}:{item_id}"
        cached = self._cache.get(cache_key)
        if isinstance(cached, StacItemSummary):
            set_cache_status("HIT")
            return cached

        base = self.info.url.rstrip("/")
        raw = await self._request_json(
            "GET",
            f"{base}/collections/{collection_id}/items/{item_id}",
            headers=self._build_headers(credentials),
        )
        item = normalize_stac_item(raw, catalog_id=self.info.id)
        set_cache_status("MISS")
        self._cache.set(cache_key, item, ttl_seconds=self._settings.metadata_cache_ttl_seconds)
        return item

    async def sign_asset_href(
        self, href: str, credentials: SessionCredentials | None = None
    ) -> str:
        """Résout les URLs s3:// publiques classiques en HTTPS si nécessaire."""
        if href.startswith("s3://"):
            parsed = urlparse(href)
            bucket = parsed.netloc
            key = parsed.path.lstrip("/")
            if credentials and credentials.aws_s3_endpoint:
                endpoint = credentials.aws_s3_endpoint.rstrip("/")
                return f"{endpoint}/{bucket}/{key}"
            return f"https://{bucket}.s3.amazonaws.com/{key}"
        return href

    def _parse_search_response(self, raw: dict[str, Any]) -> StacSearchResult:
        features = raw.get("features") or []
        items = [
            normalize_stac_item(feat, catalog_id=self.info.id)
            for feat in features
            if isinstance(feat, dict)
        ]

        next_token: str | None = None
        next_href: str | None = None
        next_link: dict[str, Any] | None = None
        for link in raw.get("links") or []:
            if isinstance(link, dict) and link.get("rel") == "next":
                next_href = str(link["href"]) if link.get("href") else None
                body = link.get("body")
                next_link = {
                    "href": next_href,
                    "method": str(link.get("method", "POST" if isinstance(body, dict) else "GET")).upper(),
                    "body": body if isinstance(body, dict) else None,
                    "merge": bool(link.get("merge", False)),
                }
                if isinstance(body, dict):
                    raw_tok = body.get("token") or body.get("next") or body.get("page")
                    if raw_tok is not None:
                        next_token = str(raw_tok)
                if next_token is None and isinstance(next_href, str):
                    qs = dict(parse_qsl(urlparse(next_href).query))
                    raw_tok = qs.get("token") or qs.get("next") or qs.get("page")
                    if raw_tok is not None:
                        next_token = str(raw_tok)
                break

        context = raw.get("context") or {}
        number_matched = raw.get("numberMatched")
        if number_matched is None and isinstance(context, dict):
            number_matched = context.get("matched")

        fc_features = [
            {
                "type": "Feature",
                "id": item.id,
                "bbox": item.bbox,
                "geometry": item.geometry,
                "properties": {
                    "id": item.id,
                    "catalog_id": item.catalog_id,
                    "collection": item.collection,
                    "datetime": item.datetime,
                    "cloud_cover": item.cloud_cover,
                    "formats": item.available_formats,
                },
            }
            for item in items
            if item.geometry is not None
        ]

        return StacSearchResult(
            catalog_id=self.info.id,
            items=items,
            number_matched=int(number_matched) if isinstance(number_matched, int) else None,
            number_returned=len(items),
            next_token=next_token,
            next_href=next_href,
            next_link=next_link,
            feature_collection={"type": "FeatureCollection", "features": fc_features},
        )


class PlanetaryComputerConnector(GenericStacConnector):
    """Connecteur Microsoft Planetary Computer avec signature SAS automatique cachée."""

    SAS_ENDPOINT = "https://planetarycomputer.microsoft.com/api/sas/v1/token"

    async def sign_asset_href(
        self, href: str, credentials: SessionCredentials | None = None
    ) -> str:
        parsed = urlparse(href)
        if not parsed.netloc.endswith(".blob.core.windows.net"):
            return await super().sign_asset_href(href, credentials)

        # Déjà signé (présence d'un paramètre SAS sig=)
        existing_qs = dict(parse_qsl(parsed.query))
        if "sig" in existing_qs:
            return href

        account = parsed.netloc.split(".")[0]
        path_parts = [p for p in parsed.path.split("/") if p]
        if not path_parts:
            return href
        container = path_parts[0]

        cache_key = f"mpc:sas:{account}:{container}"
        sas_token = self._cache.get(cache_key)
        if not isinstance(sas_token, str):
            headers: dict[str, str] = {}
            if credentials and credentials.pc_subscription_key:
                headers["Ocp-Apim-Subscription-Key"] = credentials.pc_subscription_key
            token_data = await self._request_json(
                "GET",
                f"{self.SAS_ENDPOINT}/{account}/{container}",
                headers=headers,
            )
            sas_token = str(token_data.get("token", ""))
            if sas_token:
                self._cache.set(
                    cache_key,
                    sas_token,
                    ttl_seconds=self._settings.sas_token_ttl_seconds,
                )

        if not sas_token:
            return href

        merged_qs = list(parse_qsl(parsed.query)) + list(parse_qsl(sas_token.lstrip("?")))
        return urlunparse(parsed._replace(query=urlencode(merged_qs)))


class CatalogRegistry:
    """Registre central des connecteurs STAC pré-configurés et inspection à la volée."""

    def __init__(
        self,
        *,
        settings: Settings,
        cache: CacheStore,
        security_guard: UrlSecurityGuard,
        catalog_configs: list[DefaultCatalogConfig] | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._cache = cache
        self._guard = security_guard
        self._http_client = http_client
        self._connectors: dict[str, GenericStacConnector] = {}

        for cfg in catalog_configs or DEFAULT_CATALOGS:
            info = CatalogInfo(
                id=cfg.id,
                title=cfg.title,
                url=cfg.url,
                kind=cfg.kind,
                provider=cfg.provider,
                description=cfg.description,
                requires_auth=cfg.requires_auth,
                direct_browser_cors=cfg.direct_browser_cors,
            )
            self._connectors[cfg.id] = self._build_connector(info)

    def _build_connector(self, info: CatalogInfo) -> GenericStacConnector:
        cls: type[GenericStacConnector] = GenericStacConnector
        if info.provider == "planetary-computer" or "planetarycomputer.microsoft.com" in info.url:
            cls = PlanetaryComputerConnector
        return cls(
            info,
            cache=self._cache,
            security_guard=self._guard,
            settings=self._settings,
            http_client=self._http_client,
        )

    def list_catalogs(self) -> list[CatalogInfo]:
        return [conn.info for conn in self._connectors.values()]

    def get_connector(
        self, catalog_id: str, catalog_url: str | None = None
    ) -> GenericStacConnector:
        if catalog_id in self._connectors:
            return self._connectors[catalog_id]
        if catalog_url:
            provider = (
                "planetary-computer"
                if "planetarycomputer.microsoft.com" in catalog_url
                else "generic"
            )
            info = CatalogInfo(
                id=catalog_id,
                title=catalog_id,
                url=catalog_url,
                provider=provider,
            )
            return self._build_connector(info)
        raise CatalogError(
            f"Catalogue STAC inconnu : '{catalog_id}'.",
            code="CATALOG_NOT_FOUND",
            status_code=404,
        )

    async def inspect_custom_catalog(
        self, url: str, credentials: SessionCredentials | None = None
    ) -> CatalogInfo:
        connector = self.get_connector("custom", catalog_url=url)
        return await connector.inspect_capabilities(credentials)

    async def load_item_from_url(
        self, item_url: str, credentials: SessionCredentials | None = None
    ) -> StacItemSummary:
        """Charge directement un item STAC depuis son URL JSON."""
        connector = self.get_connector("direct", catalog_url=item_url)
        raw = await connector._request_json("GET", item_url)
        if raw.get("type") != "Feature" or "assets" not in raw:
            raise CatalogError(
                "L'URL fournie ne correspond pas à un item STAC valide (GeoJSON Feature + assets).",
                code="INVALID_STAC_ITEM",
                status_code=400,
            )
        return normalize_stac_item(raw, catalog_id="direct")

    async def sign_if_needed(
        self,
        href: str,
        *,
        catalog_id: str | None = None,
        credentials: SessionCredentials | None = None,
    ) -> str:
        """Signe une URL d'asset automatiquement si elle provient de Planetary Computer ou s3://."""
        if catalog_id and catalog_id in self._connectors:
            return await self._connectors[catalog_id].sign_asset_href(href, credentials)
        if ".blob.core.windows.net" in href and "planetary-computer" in self._connectors:
            return await self._connectors["planetary-computer"].sign_asset_href(href, credentials)
        if href.startswith("s3://"):
            return await self._connectors["earth-search"].sign_asset_href(href, credentials)
        return href
