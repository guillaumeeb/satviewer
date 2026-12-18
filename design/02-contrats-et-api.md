# 02 — Contrats d'interfaces, modèles de données et API REST

## 1. Contrats internes Python (`typing.Protocol`)

Afin de maintenir un couplage faible et de permettre des tests unitaires 100 % hors ligne (`test/unit/`), les frontières entre domaines reposent sur des `Protocol` légers et des modèles de données Pydantic v2 immuables.

### 1.1 Domaine `catalogs`

```python
from typing import Protocol
from pydantic import BaseModel, Field

class CatalogInfo(BaseModel):
    id: str
    title: str
    url: str
    kind: str  # "api" | "static"
    provider: str  # "earth-search" | "planetary-computer" | "cdse" | "eopf" | "generic"
    requires_auth: bool = False
    supports_cql2: bool = False
    supports_sort: bool = False

class StacSearchRequest(BaseModel):
    catalog_id: str
    collections: list[str] = Field(default_factory=list)
    bbox: tuple[float, float, float, float] | None = None
    intersects: dict | None = None
    datetime_range: str | None = None  # ISO8601 interval "start/end"
    max_cloud_cover: float | None = Field(default=None, ge=0, le=100)
    cql2_filter: dict | None = None
    limit: int = Field(default=20, ge=1, le=100)
    next_token: str | None = None

class CatalogConnector(Protocol):
    async def get_collections(self, credentials: SessionCredentials | None = None) -> list[CollectionSummary]: ...
    async def search(self, query: StacSearchRequest, credentials: SessionCredentials | None = None) -> StacSearchResult: ...
    async def get_item(self, collection_id: str, item_id: str, credentials: SessionCredentials | None = None) -> StacItemSummary: ...
    async def sign_asset_href(self, href: str, credentials: SessionCredentials | None = None) -> str: ...
```

### 1.2 Domaine `arco`

```python
from typing import Protocol
from pydantic import BaseModel

class RasterMetadata(BaseModel):
    source_url: str
    format: str  # "cog" | "zarr" | "geozarr"
    bounds_wgs84: tuple[float, float, float, float]
    crs: str
    width: int
    height: int
    bands: list[str]
    dtype: str
    nodata: float | int | None = None
    overviews: list[int]  # facteurs ou niveaux de pyramide détectés
    minzoom: int
    maxzoom: int
    has_overviews: bool

class TileRenderParams(BaseModel):
    assets: list[str] | None = None      # ex. ["red", "green", "blue"] ou variables Zarr
    expression: str | None = None        # ex. "(b1-b2)/(b1+b2)" pour NDVI
    colormap: str | None = None          # ex. "viridis", "rdylgn", "terrain"
    rescale: list[tuple[float, float]] | None = None
    resampling: str = "bilinear"         # "nearest" | "bilinear" | "cubic"
    nodata: float | None = None
    tile_size: int = 256                 # 256 | 512
    output_format: str = "png"           # "png" | "webp" | "terrarium"

class TileResult(BaseModel):
    content: bytes
    media_type: str
    overview_level: int | None = None
    upstream_ms: float = 0.0
    cache_status: str = "MISS"           # "HIT" | "MISS" | "BYPASS"

class RasterReader(Protocol):
    def inspect(self, source_url: str, group: str | None = None, variable: str | None = None) -> RasterMetadata: ...
    def read_tile(self, source_url: str, z: int, x: int, y: int, params: TileRenderParams) -> TileResult: ...
    def point_query(self, source_url: str, lon: float, lat: float, params: TileRenderParams) -> PointQueryResult: ...

class VectorReader(Protocol):
    def inspect(self, source_url: str) -> VectorMetadata: ...
    def query_geoarrow(
        self,
        source_url: str,
        bbox: tuple[float, float, float, float] | None = None,
        columns: list[str] | None = None,
        limit: int = 50_000,
    ) -> bytes: ...  # Apache Arrow IPC stream (GeoArrow)
```

### 1.3 Domaine `infra` & `security`

```python
from typing import Protocol, TypeVar

T = TypeVar("T")

class CacheStore(Protocol):
    def get(self, key: str) -> object | None: ...
    def set(self, key: str, value: object, ttl_seconds: int) -> None: ...
    def delete(self, key: str) -> None: ...
    def clear(self) -> None: ...

class UrlSecurityGuard(Protocol):
    def validate_remote_url(self, url: str) -> str: ...  # Lève UnsafeUrlError si SSRF / schéma interdit
```

---

## 2. Spécification de l'API REST (`/api/v1`)

Toutes les réponses JSON utilisent un format d'erreur uniforme :
```json
{
  "error": {
    "code": "UPSTREAM_TIMEOUT",
    "message": "Le catalogue STAC distant n'a pas répondu dans le délai imparti (10s).",
    "details": { "catalog_id": "cdse" }
  }
}
```

### 2.1 En-têtes HTTP transverses (Télémétrie & Session)

| En-tête | Sens | Rôle |
| :--- | :--- | :--- |
| `Server-Timing` | Réponse | `app;dur=142.3, upstream;dur=98.1, render;dur=44.2` (`EX-NF-18`, `US-PERF-02`) |
| `X-Cache` | Réponse | `HIT` \| `MISS` \| `BYPASS` (`US-PERF-02`) |
| `X-Overview-Level` | Réponse | Niveau d'overview / pyramide utilisé pour la tuile (ex. `2` ou `r20m`), sinon `native` (`EX-D-26`, `US-PERF-03`) |
| `Access-Control-Expose-Headers` | Réponse | `Server-Timing, X-Cache, X-Overview-Level, Content-Length, X-Feature-Count, X-Overture-Release, X-Parquet-Source` |
| `X-Session-Token` | Requête (opt.) | Identifiant opaque de session pointant vers le coffre mémoire de credentials optionnels (jamais en query string) |

### 2.2 Endpoints exposés

#### Santé, configuration & exemples
| Méthode | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/health` | Statut du backend, version, état du cache (`EX-NF-19`). |
| `GET` | `/api/v1/presets` | Retourne les fonds cartographiques par défaut (OSM, Satellite, Topo, Sombre) et les **4 exemples pré-configurés** (`SC-01` Sentinel-2 COG, `SC-02` EOPF Zarr, `SC-03` MNT 3D, `SC-04` Mosaïque) + 1 exemple GeoParquet. |

#### Catalogues STAC (`catalogs`)
| Méthode | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/api/v1/catalogs` | Liste des catalogues pré-configurés (`earth-search`, `planetary-computer`, `cdse`, `eopf-samples`) + leurs capacités (`/conformance`). |
| `POST` | `/api/v1/catalogs/inspect` | Valide et inspecte un catalogue STAC personnalisé (API ou statique) sans le persister côté serveur. |
| `GET` | `/api/v1/catalogs/{catalog_id}/collections` | Liste des collections disponibles (mise en cache TTL 10 min). |
| `POST` | `/api/v1/catalogs/search` | Exécute une recherche STAC unifiée (`StacSearchRequest` incluant `next_link` pour la pagination universelle `body.next` / `body.token` / `page`) et renvoie `FeatureCollection` normalisée, formats ARCO typés et `next_link`. |
| `GET` | `/api/v1/catalogs/item` | Charge un item STAC direct depuis `catalog_id` + `collection_id` + `item_id`, ou depuis une `url` d'item STAC directe (`EX-F-05`, `EX-F-11`). |
| `GET` | `/api/v1/catalogs/sign` | Signe ou résout une URL d'asset (ex. SAS Planetary Computer ou `s3://` → HTTPS) afin de permettre la lecture directe navigateur (`EX-D-02`). |

#### Données ARCO — Rasters (COG, Zarr/GeoZarr, MNT 3D) (`tiles`)
| Méthode | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/api/v1/cog/info` | Métadonnées COG (CRS, emprise, bandes, overviews, `minzoom`/`maxzoom`, statistiques 2–98 %). Params : `url` (ou `item_url` + `assets`). |
| `GET` | `/api/v1/cog/tiles/{z}/{x}/{y}.{ext}` | Tuile raster dynamique PNG/WebP pour un COG ou multi-assets STAC (RGB, expression NDVI, colormap, rescale). |
| `GET` | `/api/v1/cog/point` | Interrogation ponctuelle `(lon, lat)` retournant les valeurs réelles par bande (`EX-D-10`). |
| `GET` | `/api/v1/dem/tiles/{z}/{x}/{y}.png` | Tuile d'élévation encodée **Terrarium** (`raster-dem` MapLibre 3D) à partir d'un COG ou Zarr MNT (`EX-V-13`). |
| `GET` | `/api/v1/zarr/tree` | Introspection d'un store Zarr/GeoZarr v2/v3 : arborescence des groupes, variables affichables, dimensions, niveaux de pyramide/résolution (`r60m`/`r20m`/`r10m` ou `multiscales`), CRS et emprise (`EX-D-14`). |
| `GET` | `/api/v1/zarr/tiles/{z}/{x}/{y}.{ext}` | Tuile raster dynamique pour une variable ou composition RGB (3 variables) Zarr/GeoZarr avec sélection automatique de niveau de pyramide selon `z` et tranche de dimensions (`sel=time:0`). |
| `GET` | `/api/v1/zarr/point` | Valeur réelle d'une ou plusieurs variables Zarr/GeoZarr au point `(lon, lat)`. |

#### Mosaïques virtuelles (`mosaics`)
| Méthode | Endpoint | Description |
| :--- | :--- | :--- |
| `POST` | `/api/v1/mosaics` | Enregistre une mosaïque virtuelle (liste d'items STAC ou requête STAC + règle de priorité `date_desc` \| `cloud_asc` \| `selection_order`) et retourne `{ mosaic_id, bounds, minzoom, maxzoom, item_count }`. |
| `GET` | `/api/v1/mosaics/{mosaic_id}/tiles/{z}/{x}/{y}.{ext}` | Tuile raster dynamique de la mosaïque (ne lit que les items intersectant la tuile, `nodata` transparent, rendu homogène). |
| `GET` | `/api/v1/mosaics/{mosaic_id}/point` | Valeur au point `(lon, lat)` dans la mosaïque selon la priorité active. |

#### Données ARCO — Vecteurs GeoParquet & Bâtiments OSM (`vectors`)
| Méthode | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/api/v1/geoparquet/info` | Métadonnées GeoParquet : CRS, emprise globale, nombre de lignes/row-groups, schéma des colonnes et statistiques d'échantillon (`EX-D-21`). |
| `GET` | `/api/v1/geoparquet/arrow` | Retourne un flux binaire **GeoArrow / Arrow IPC** (`application/vnd.apache.arrow.stream`) filtré par `bbox` (pruning row-group + filtre vectorisé PyArrow), avec projection de colonnes (`columns=...`) et garde-fou `limit` (`EX-D-18`, `EX-D-19`, `EX-NF-03`). |
| `GET` | `/api/v1/geoparquet/osm-buildings/info` | Résout les partitions GeoParquet 1.1 **Overture Maps / OSM** couvrant une `bbox` (garde-fou `<= 0,45°`, index 512 partitions caché 1h). |
| `GET` | `/api/v1/geoparquet/osm-buildings/arrow` | Streame les bâtiments OSM/Overture (`id`, `height`, `num_floors`, `class`, `subtype`) en **GeoArrow IPC** avec filtre optionnel `min_height` (`EX-D-21b`). |

#### Credentials optionnels de session (`session`)
| Méthode | Endpoint | Description |
| :--- | :--- | :--- |
| `POST` | `/api/v1/session/credentials` | Enregistre en mémoire serveur (TTL 2h) des credentials optionnels (clé API Planetary Computer, client/token OAuth2 CDSE, clés S3) et renvoie un `session_token` opaque (jamais les secrets). |
| `GET` | `/api/v1/session/status` | Indique quels fournisseurs ont des credentials actifs (serveur env ou session) sans jamais renvoyer de secret (`EX-V-06`). |
| `DELETE` | `/api/v1/session/credentials` | Purge immédiatement les credentials de la session courante. |

> **Note sécurité tuiles + session :** MapLibre GL JS permet d'injecter l'en-tête `X-Session-Token` sur les requêtes de tuiles via `transformRequest`, ce qui évite totalement de placer le token dans l'URL des tuiles (`EX-NF-13`).

---

## 3. Contrats TypeScript clés côté Frontend

```typescript
export type LayerKind = "cog" | "zarr" | "geoparquet" | "mosaic" | "dem" | "stac-footprints";

export interface LayerState {
  id: string;
  name: string;
  kind: LayerKind;
  visible: boolean;
  opacity: number;             // 0..1
  bounds: [number, number, number, number];
  minzoom: number;
  maxzoom: number;
  overviews?: string[] | number[];
  isTerrainSource?: boolean;   // Si true, utilisé comme source raster-dem 3D
  sourceConfig: Record<string, unknown>;
  renderConfig: {
    preset?: string;
    assets?: string[];
    expression?: string;
    colormap?: string;
    rescale?: [number, number][];
    resampling?: "nearest" | "bilinear" | "cubic";
    vectorStyle?: VectorStyleConfig;
  };
}

export interface TelemetrySample {
  category: "stac" | "cog" | "zarr" | "mosaic" | "dem" | "geoparquet" | "basemap";
  layerId?: string;
  clientDurationMs: number;
  serverDurationMs?: number;
  upstreamDurationMs?: number;
  cacheStatus: "HIT" | "MISS" | "BYPASS" | "N/A";
  overviewLevel?: string;
  transferBytes?: number;
  status: "ok" | "error" | "aborted";
  httpStatus?: number;
  errorMessage?: string;
  timestamp: number;
}
```
