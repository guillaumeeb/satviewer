# Référence API REST & Mode Direct-First

## Stratégie Direct-First (Navigateur vs Backend)

| Opération | Mode Direct JS (prioritaire) | Bascule Backend Python |
| :--- | :--- | :--- |
| Recherche / collections STAC | `fetch` direct vers catalogues CORS (Element84, Planetary Computer, EOPF) | `/api/v1/catalogs/*` si CORS bloqué ou credentials de session actifs |
| COG mono-fichier (EPSG:4326/3857) | Protocole `cog-direct://` via `geotiff.js` (HTTP Range Requests + overviews) | `/api/v1/cog/tiles/{z}/{x}/{y}.png` si projection UTM, multi-assets RGB/NDVI ou CORS bloqué |
| MNT 3D | Tuiles Terrarium directes ou `dem-direct://` | `/api/v1/dem/tiles/{z}/{x}/{y}.png` (Terrarium dynamique avec buffer anti-couture) |
| Zarr / GeoZarr EOPF | Introspection/tuilage backend avec sélection automatique `r60m`/`r20m`/`r10m` | `/api/v1/zarr/tree` et `/api/v1/zarr/tiles/{z}/{x}/{y}.png` |
| GeoParquet | Rendu GPU direct via **deck.gl** depuis flux binaire **GeoArrow IPC** | `/api/v1/geoparquet/arrow` (pruning row-group + projection de colonnes) |
| Mosaïque virtuelle | Assemblage multi-items à la volée | `/api/v1/mosaics` et `/api/v1/mosaics/{id}/tiles/{z}/{x}/{y}.png` |

## En-têtes de télémétrie HTTP

Toutes les réponses `/api/v1/*` exposent :
- `Server-Timing: app;dur=..., upstream;dur=..., render;dur=...`
- `X-Cache: HIT | MISS | BYPASS`
- `X-Overview-Level: ovr-4x | r60m | native` (sur les tuiles)
- `Access-Control-Expose-Headers: Server-Timing, X-Cache, X-Overview-Level, Content-Length`

## Interopérabilité Python / `lonboard`

Le module `satviewer.arco.geoparquet.GeoParquetReader` est indépendant de FastAPI et utilisable directement dans un notebook Python :

```python
from satviewer.arco.geoparquet import GeoParquetReader
from satviewer.config import Settings
from satviewer.infra.cache import LRUCacheStore
from satviewer.security.ssrf import DefaultUrlSecurityGuard

reader = GeoParquetReader(
    cache=LRUCacheStore(),
    security_guard=DefaultUrlSecurityGuard(),
    settings=Settings(),
)
layer = reader.to_lonboard_layer("https://.../data.parquet", bbox=(1.0, 43.0, 2.0, 44.0))
```
