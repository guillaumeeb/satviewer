# 03 — Conception détaillée du moteur ARCO, des overviews et de la 3D

Ce document détaille les mécanismes techniques sensibles afin d'assurer la conformité aux scénarios de référence `SC-01` à `SC-07`.

---

## 1. Pipeline COG et gestion des overviews (`SC-01`, `EX-D-06..10`, `EX-D-22`)

1. **Ouverture paresseuse & Pool LRU par thread** : `CogReader` maintient un `_ThreadLocalReaderCache` (max 16 handles distants ouverts par thread) réutilisant les connexions HTTP keep-alive, les en-têtes IFD (`GDAL_INGESTED_BYTES_AT_OPEN=65536`) et le cache de blocs GDAL (`256 Mo` VSI + `256 Mo` GDAL). Les fichiers locaux restent ouverts via `with Reader(...)` pour éviter tout verrouillage Windows. Les COG `uint8` sautent l'étape `preview` dans `/cog/info`.
2. **Sélection automatique d'overview** :
   - À la réception d'une tuile `(z, x, y)`, `rio-tiler` calcule la résolution cible en mètres/pixel de la tuile dans le CRS natif et sélectionne automatiquement le niveau d'overview interne (`decimations`) le plus proche.
   - Le niveau d'overview choisi est retourné dans l'en-tête `X-Overview-Level` pour le tiroir de télémétrie.
3. **Garde-fou `minzoom` (`EX-D-24`)** :
   - Lors de `/api/v1/cog/info`, le backend calcule `minzoom` à partir de la résolution du niveau d'overview le plus grossier (ou de la taille native si aucun overview n'existe) afin qu'une tuile ne lise jamais plus d'un plafond configurable de pixels sources (`<= 2048×2048` pixels bruts par tuile).
   - Le frontend configure ce `minzoom` sur la source MapLibre (`512×512` WebP pour diviser par 4 le nombre de requêtes) et affiche l'avertissement « Zoomer pour afficher la donnée » (`EX-V-03`).
4. **Multi-assets parallèles, Expressions & Alias SWIR** :
   - Les compositions multi-bandes (RGB, NDVI, **NDSI** `(green - swir16) / (green + swir16)`, **Fausses couleurs Neige SWIR** `Red/Green/SWIR1`, `SWIR1/NIR/Red`, `SWIR2/NIR/Red`) lisent toutes leurs bandes **en parallèle** dans un `ThreadPoolExecutor`, résolvent automatiquement les alias entre catalogues (`swir16`↔`B11`, `swir22`↔`B12`, `green`↔`B03`, etc.), évaluent les expressions via un AST sécurisé et encodent en **WebP rapide** (`method=2`, alpha `nodata = 0`).
   - Les fichiers non-ARCO (ex. `.jp2` requester-pays `sentinel-2-l1c`) sont détectés en amont et rejetés proprement (`400 UNSUPPORTED_OR_FORBIDDEN_ASSET`).

---

## 2. Pipeline Zarr / GeoZarr & Copernicus EOPF (`SC-02`, `EX-D-11..16`, `EX-D-23`)

Les produits **Copernicus EOPF Zarr** (ex. Sentinel-2 L2A EOPF) ont une structure hiérarchique spécifique qu'un lecteur générique basique ne gère pas toujours seul. Le module `satviewer/arco/zarr_reader.py` adopte une stratégie en 4 étapes :

1. **Ouverture & métadonnées consolidées (Zarr v2 & Zarr v3 natif)** :
   - Support de **Zarr v2** (`.zmetadata` / `.zgroup` via `zarr` + `fsspec`) et **lecteur natif HTTP Range Zarr v3** (`satviewer/arco/zarr_v3.py`) compatible Python 3.10+ : lit `zarr.json` consolidé en 1 GET, supporte le codec **`sharding_indexed`** (lecture de l'index de fin de shard via `HEAD` + `Range`, mise en cache de l'index, puis lecture par HTTP Range uniquement des sous-chunks `1024×1024` intersectants décompressés par `numcodecs.Blosc`/`gzip`/`zlib`).
2. **Détection géospatiale & pyramides multi-résolutions** :
   - Détection du CRS via priorité : (a) GeoZarr v3 `proj:code` / `spatial:transform` / `spatial:bbox` / `spatial_ref`, (b) attributs STAC/EOPF (`proj:epsg`, `_CRS`), (c) fallback WGS84.
   - Détection de pyramide multi-résolutions :
     - **Cas A (GeoZarr v3 `multiscales.layout`)** : ex. Copernicus EOPF `sentinel-2-l2a-zarr3` offrant 6 niveaux (`r720m`, `r360m`, `r120m`, `r60m`, `r20m`, `r10m`) avec `spatial:transform` exact par niveau.
     - **Cas B (Hiérarchie EOPF v2)** : groupes frères `r60m`/`r20m`/`r10m` sous `measurements/reflectance`.
     - **Cas C (Niveau unique)** : calcul strict d'un `minzoom` garde-fou (`EX-D-24`).
3. **Sélection du niveau & lecture partielle de chunks** :
   - Pour une tuile `(z, x, y)`, le lecteur calcule la résolution cible en unités du CRS natif et sélectionne automatiquement le niveau de pyramide (ex. `r60m` aux zooms régionaux `z=8..10`, `r20m` à `z=11..12`, `r10m` à `z>=13`) ; l'identifiant du niveau est exposé dans `X-Overview-Level`.
   - La bbox de la tuile est reprojetée dans le CRS natif avec une marge de 2 pixels (pour éviter les artefacts d'interpolation aux bords), puis seul le slice `x/y` correspondant (`da.sel(x=slice(...), y=slice(...))`) est lu : Zarr ne télécharge que les chunks intersectés.
   - Si des dimensions non spatiales existent (`time`, `band`, `level`), la tranche choisie par l'utilisateur (`sel=...`, défaut index `0`) est appliquée **avant** la lecture des chunks.
4. **Reprojection & rendu unifié** :
   - Le sous-tableau lu en mémoire est passé au même moteur de reprojection (`rasterio.warp.reproject` / `rio-tiler`) et de colorisation (RGB 3 variables, expression, colormap, alpha `nodata`) que le pipeline COG.

---

## 3. Pipeline MNT en 3D (`SC-03`, `EX-V-12..19`)

Pour offrir un rendu 3D fluide (`>= 30–60 FPS`) avec drapage natif de toutes les couches satellites :

1. **Encodage dynamique Terrarium côté backend** (`/api/v1/dem/tiles/{z}/{x}/{y}.png`) :
   - Le backend lit la tuile d'altitude en mètres (`float32`) depuis un COG MNT (ex. **Copernicus DEM GLO-30**) ou un Zarr d'élévation, avec une petite bordure tampon (`buffer=1..2 px`) pour éviter les coutures entre tuiles 3D adjacentes.
   - Chaque altitude $h$ (en mètres, `nodata` ramené à `0.0`) est encodée en RGB 24 bits selon le standard **Mapzen Terrarium** (précision $1/256\text{ m} \approx 4\text{ mm}$) :
     $$v = \text{clip}(h + 32768.0,\; 0,\; 65535.996)$$
     $$R = \lfloor v / 256 \rfloor,\quad G = \lfloor v \rfloor \bmod 256,\quad B = \lfloor (v - \lfloor v \rfloor) \times 256 \rfloor$$
2. **Consommation côté MapLibre GL JS** :
   - Déclaration d'une source `raster-dem` avec `encoding: "terrarium"`, `tileSize: 256`.
   - Activation via `map.setTerrain({ source: demSourceId, exaggeration })`.
   - **Drapage automatique** : toutes les couches raster MapLibre (OpenStreetMap, COG Sentinel-2, Zarr EOPF, Mosaïques) ainsi que le **hillshade** (couche MapLibre `type: "hillshade"` branchée sur la même source `raster-dem`) se drapent nativement sur le maillage 3D.
   - **Colorisation hypsométrique combinée** : l'utilisateur peut activer simultanément le MNT comme source de relief 3D **et** comme couche raster colorisée (via `/api/v1/cog/tiles/...?colormap=terrain`).
   - **Mode Globe optionnel** : bascule `map.setProjection({ type: "globe" | "mercator" })`.

---

## 4. Pipeline Mosaïque virtuelle (`SC-04`, `EX-D-27..30`, `EX-F-21..24`)

1. **Création (`POST /api/v1/mosaics`)** :
   - Reçoit une liste d'items STAC (IDs + catalogue ou URLs d'items) et une stratégie de tri (`date_desc`, `cloud_asc`, `selection_order`).
   - Calcule l'emprise globale union, trie les items une seule fois selon la stratégie choisie, vérifie le plafond d'items (ex. max 50 items par mosaïque), calcule `minzoom` global et enregistre la définition dans `MosaicRegistry` (cache TTL 2h) sous un `mosaic_id`.
2. **Tuilage asynchrone parallélisé (`GET /api/v1/mosaics/{mosaic_id}/tiles/{z}/{x}/{y}.{ext}`)** :
   - Filtrage spatial rapide en mémoire : ne conserve que les items dont la bbox intersecte la bbox WGS84 de la tuile `(z, x, y)`.
   - Exécution non bloquante : chaque lecture d'item et chaque bande spectrale (avec résolution d'alias `swir16`↔`B11`, etc.) est exécutée dans le pool de threads (`anyio.to_thread.run_sync`) et parallélisée par lots (`asyncio.gather`, lots de 3 items recouvrants) pour éviter toute sérialisation sur la boucle `asyncio`.
   - Fusion `FirstMethod` : remplit uniquement les pixels encore `nodata` dans l'ordre de priorité choisi et court-circuite dès que la tuile est pleine (`np.all(composite_mask)`).
   - Rendu homogène (`512×512` WebP) sur toute l'étendue (ex. `SC-04` Pyrénées en composition SWIR `Red/Green/SWIR1`, `rescale: [0, 4500]`).

---

## 5. Pipeline GeoParquet & Bâtiments OSM / Overture → GeoArrow → deck.gl (`SC-05`, `EX-D-17..21b`, `EX-NF-03`)

1. **Lecture sélective Python (`satviewer/arco/geoparquet.py` & `osm_buildings.py`)** :
   - Introspection des métadonnées Parquet (`geo` metadata JSON, colonnes struct `bbox` GeoParquet 1.1, schéma Arrow) sans lire les données.
   - Pour les **bâtiments OSM / Overture Maps** (`/api/v1/geoparquet/osm-buildings/arrow`) : `OsmBuildingsService` lit l'index STAC `stac.overturemaps.org/{latest}/buildings/building/collection.json` (512 emprises de partitions cachées 1h), vérifie le garde-fou `<= 0,45°`, résout les partitions Azure Blob GeoParquet 1.1 intersectantes et projette `id`, `height`, `num_floors`, `class`, `subtype`.
   - Double accélération spatiale : **row-group pruning** sur les statistiques Parquet `bbox` **puis pré-filtrage vectorisé PyArrow** (`pyarrow.compute` sur `bbox.xmin/ymin/xmax/ymax`) avant décodage WKB Shapely.
   - Encodage en table **GeoArrow** (`geoarrow.wkb`, `EPSG:4326`) sérialisée en **Arrow IPC Stream**, et helper `to_lonboard_layer()` utilisable en notebook Python (`EX-NF-03`).
2. **Rendu GPU 3D Frontend (`deck.gl`)** :
   - Le frontend décode le flux binaire avec `apache-arrow` (`tableFromIPC`) + parseur WKB léger (`directArco.js`) et rend les bâtiments en WebGL via `deck.gl` (`GeoJsonLayer` avec `extruded: true`, `getElevation` en mètres réels sur `height`, coloration par hauteur/classe et inspection au clic).

---

## 6. Flux de télémétrie et séquence d'exécution (`US-PERF-01..04`)

La source PlantUML complète est enregistrée dans [`design/sequence-tile-and-telemetry.puml`](./sequence-tile-and-telemetry.puml).

```plantuml
@startuml
title Séquence — Requête STAC, Tuilage ARCO (Overviews + Cache) et Télémétrie

actor Utilisateur as User
participant "UI / MapEngine\n(MapLibre + deck.gl)" as UI
participant "ApiClient &\nTelemetryCollector" as Client
participant "TelemetryMiddleware\n(FastAPI)" as MW
participant "Catalogs / ARCO\nService" as Core
participant "CacheStore\n(LRU + TTL)" as Cache
participant "STAC / Stockage Objet\n(S3 / HTTP / Azure)" as Remote

== 1. Requête STAC ==
User -> UI : Lance recherche STAC (bbox, dates)
UI -> Client : searchStac(query) [AbortController]
Client -> Client : inFlight++, t0 = now()
Client -> MW : POST /api/v1/catalogs/search
MW -> Core : connector.search(query)
Core -> Cache : get(search_key)
alt Cache MISS
  Core -> Remote : POST /search (STAC API)
  Remote --> Core : FeatureCollection (dt_upstream)
  Core -> Cache : set(search_key, result, ttl=120s)
end
Core --> MW : result + upstream_ms + cache=MISS
MW --> Client : 200 JSON\nServer-Timing: app;dur=..., upstream;dur=...\nX-Cache: MISS
Client -> Client : inFlight--, enregistre latence STAC\n(moyenne 20 dernières)
Client --> UI : Affiche emprises + met à jour Bandeau Bas

== 2. Tuilage ARCO avec Overviews & Télémétrie ==
UI -> Client : Charge tuile COG/Zarr (z, x, y)
Client -> Client : inFlight++, démarre chrono Vue (jusqu'à MapLibre idle)
Client -> MW : GET /api/v1/cog/tiles/{z}/{x}/{y}.png
MW -> Core : read_tile(url, z, x, y, params)
Core -> Cache : get(tile_key)
alt Cache HIT
  Cache --> Core : bytes PNG + overview_level
  Core --> MW : cache=HIT, upstream_ms=0
else Cache MISS
  Core -> Remote : HTTP Range Request (overview adapté au zoom z)
  Remote --> Core : blocs / chunks partiels (dt_upstream)
  Core -> Core : reprojection + colormap + alpha nodata
  Core -> Cache : set(tile_key, bytes, ttl=600s)
  Core --> MW : cache=MISS, overview_level, upstream_ms
end
MW --> Client : 200 image/png\nServer-Timing: app;dur=..., upstream;dur=...\nX-Cache: HIT|MISS\nX-Overview-Level: 2
Client -> Client : inFlight--, maj Moy/P95 (100 tuiles),\nHit %, volume Ko/Mo
UI -> Client : événement MapLibre "idle"
Client -> Client : fige temps complet de chargement de la Vue
Client --> UI : Rafraîchit Bandeau Bas & Tiroir Détaillé
@enduml
```
