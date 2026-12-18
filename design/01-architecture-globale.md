# 01 — Architecture globale et découpage fonctionnel

## 1. Contexte et impacts

### Entrées de référence
- Cahier des charges `AGENTS.md` (incluant les statistiques de latence en bas de l'écran).
- Spécifications `specs/01` à `specs/06` (`EX-F-*`, `EX-D-*`, `EX-V-*`, `EX-NF-*`, `EX-M-*`, `US-PERF-*`, `SC-01..07`).
- Dépôt actuellement vierge de code source (`src/`, `test/`, `doc/` à créer après validation de la conception).

### Contraintes structurantes
- **Application web autonome** : Frontend JavaScript/TypeScript (`MapLibre GL JS` + `deck.gl`) communiquant uniquement via HTTP/REST avec un Backend **Python >= 3.12** (FastAPI).
- **Lecture partielle ARCO** : le backend agit comme moteur de tuilage et de découpage à la demande (HTTP Range Requests, chunks Zarr, row groups GeoParquet) afin de ne jamais transférer inutilement des produits satellites complets au navigateur.
- **Accès public + credentials optionnels** : fonctionnement immédiat sans authentification pour Element84, Planetary Computer (signature SAS anonyme) et échantillons publics EOPF/CDSE ; injection sécurisée de credentials optionnels côté serveur ou en session éphémère.
- **Observabilité temps réel** : chaque réponse backend instrumentée (`Server-Timing`, `X-Cache`, `X-Overview-Level`) pour alimenter le bandeau de latence en bas de l'écran.
- **Points d'attention Python** :
  - Les bibliothèques géospatiales natives (`rasterio`/GDAL, `zarr`, `pyarrow`) exécutent des I/O et décompressions bloquantes : elles doivent tourner dans un pool de threads dédié (`anyio.to_thread.run_sync` / endpoints `def` FastAPI ou `ThreadPoolExecutor` borné) pour ne jamais bloquer la boucle événementielle `asyncio` (`EX-NF-11`).
  - Les environnements GDAL/VSICURL doivent être configurés proprement (`GDAL_HTTP_MULTIRANGE=YES`, `GDAL_HTTP_MERGE_CONSECUTIVE_RANGES=YES`, `CPL_VSIL_CURL_CACHE_SIZE`, `VSI_CACHE=TRUE`) pour maximiser l'efficacité des lectures COG.
  - Le typage statique strict (`typing.Protocol`, Pydantic v2, `mypy` / `ruff`) sécurise les frontières entre domaines.

---

## 2. Découpage fonctionnel

L'architecture est découpée par **domaines fonctionnels** (et non en couches techniques monolithiques) afin de limiter le couplage transversal et d'interdire toute dépendance circulaire.

### 2.1 Backend Python (`src/backend/satviewer/`)

| Domaine / Composant | Responsabilité unique | Dépendances directes |
| :--- | :--- | :--- |
| **`api` (Couche HTTP FastAPI)** | Valider les requêtes HTTP/JSON, orchestrer les appels aux services métiers, formater les réponses (JSON, PNG/WebP, Arrow IPC) et propager les codes d'erreur HTTP. Ne contient **aucune** logique géospatiale. | `catalogs`, `arco`, `mosaics`, `security`, `infra` |
| **`catalogs` (Domaine STAC)** | Gérer le registre des catalogues STAC, normaliser la recherche `/search`, la navigation statique, la détection `/conformance`, et la signature/résolution d'URLs d'assets (`EarthSearch`, `PlanetaryComputer`, `CDSE/EOPF`, `GenericSTAC`). | `security` (Validation URL + credentials), `infra` (Cache, Timing) |
| **`arco` (Domaine ARCO)** | Introspecter et lire à la demande les formats ARCO : tuilage & point-query **COG**, introspection & tuilage **Zarr/GeoZarr EOPF**, encodage **MNT Terrarium**, filtrage & streaming **GeoParquet → GeoArrow**, calcul d'expressions/colormaps et sélection d'overviews. | `security` (SSRF + credentials), `infra` (Cache, Timing) |
| **`mosaics` (Domaine Mosaïque)** | Enregistrer des définitions de mosaïques virtuelles (liste d'items ou requête STAC), filtrer les items intersectant chaque tuile, trier selon la stratégie de recouvrement (`date_desc`, `cloud_asc`, `selection_order`) et déléguer la fusion de pixels. | `catalogs` (résolution/signature assets), `arco` (lecture/rendu raster), `infra` (Cache) |
| **`security` (Sécurité & Accès)** | Garantir la protection SSRF (validation stricte schémas + résolution DNS anti-IP privées) et gérer le coffre de credentials éphémères de session en mémoire (TTL, jamais journalisés ni mis en URL). | `infra` (Configuration) |
| **`infra` (Socle transverse)** | Fournir le contrat `CacheStore` (implémentation LRU + TTL thread-safe), le middleware de télémétrie HTTP (`Server-Timing`, `X-Cache`), les utilitaires de mesure `upstream`, la configuration et les logs structurés. | Aucune dépendance vers les domaines métiers |

> **Règle d'acyclicité :** `api → {mosaics, catalogs, arco, security} → {security, infra} → infra`. Aucun domaine métier ne dépend de `api`, et `arco` ne dépend pas de `catalogs` (les URLs sont déjà signées/résolues avant d'entrer dans `arco`, ou un résolveur abstrait est injecté).

### 2.2 Frontend Web (`src/frontend/`)

| Composant | Responsabilité unique | Dépendances directes |
| :--- | :--- | :--- |
| **`app.js` (Contrôleur UI & État)** | Orchestrer les 5 zones (4 onglets gauches : **Exemples**, **STAC** paginé multi-pages, **OSM 3D**, **URL** ; panneau droit avec **`RAZ couches`** et symbologie **SWIR/NDSI** ; barre flottante avec bascule **`Emprises`** ; bandeau bas `<= 36 px`). | `api.js`, `mapEngine.js`, `directArco.js`, `telemetry.js` |
| **`directArco.js` (Moteur Direct-First & GeoArrow)** | Enregistrer les protocoles MapLibre `cog-direct://` et `dem-direct://` (lecture directe navigateur par HTTP Range via `geotiff.js` sans tile server), `sat-tile://` (tuiles backend instrumentées + `X-Session-Token`), et décoder les flux binaires **GeoArrow IPC / WKB** pour deck.gl. | `api.js`, `telemetry.js` |
| **`mapEngine.js` (Moteur 2D/3D)** | Piloter **MapLibre GL JS** (fonds cartographiques, tuiles raster `512px` WebP, terrain `raster-dem` Terrarium + exagération + hillshade, mode Globe) et **deck.gl** (`MapboxOverlay` pour emprises STAC masquables et couches vectorielles/bâtiments OSM 3D extrudés en mètres réels). | `directArco.js`, `telemetry.js` |
| **`api.js` (Client HTTP Direct-First & Annulation)** | Exécuter en priorité les requêtes STAC directement vers les catalogues CORS (avec repli backend transparent), gérer `AbortController`, suivre les liens `next_link` (Element84 `body.next`, MPC/EOPF `body.token`), injecter `X-Session-Token` et alimenter `telemetry.js`. | `telemetry.js` |
| **`telemetry.js` (Collecteur de métriques)** | Mesurer latences client, parser `Server-Timing`, `X-Cache` et `X-Overview-Level`, suivre la proportion **Direct JS vs Backend**, fenêtres glissantes (20 STAC / 100 tuiles), P95, `in-flight`, erreurs, exclusion des `AbortError` et temps de chargement de vue jusqu'à MapLibre `idle`. | Aucune dépendance UI |

---

## 3. Diagramme de composants (PlantUML)

La source complète est enregistrée dans [`design/components-overview.puml`](./components-overview.puml).

```plantuml
@startuml
title Architecture des composants — Portail de visualisation de données satellites

skinparam componentStyle rectangle
skinparam shadowing false
skinparam packageStyle rectangle

package "Frontend Web (ES Modules natif + MapLibre + deck.gl)" {
  [App Controller\n(Exemples, STAC paginé,\nOSM 3D, Layers, SWIR/NDSI)] as AppStore
  [Direct ARCO Engine\n(cog-direct://, dem-direct://,\nsat-tile://, GeoArrow/WKB)] as DirectArco
  [StatusBar & Telemetry Drawer\n(Bas d'écran <= 36px)] as StatusBar
  [MapEngine 2D/3D\n(MapLibre 512px WebP + deck.gl\nEmprises & Bâtiments OSM 3D)] as MapEngine
  [API Client Direct-First\n& AbortManager] as ApiClient
  [TelemetryCollector\n(Moy/P95, Cache, Direct %, Idle)] as Telemetry

  interface "IMapController" as IMap
  interface "ITelemetryFeed" as ITel

  MapEngine -up- IMap
  Telemetry -up- ITel

  AppStore --> IMap
  AppStore --> ApiClient
  AppStore --> StatusBar
  StatusBar --> ITel
  MapEngine --> DirectArco : protocoles directs / tuiles
  DirectArco --> ApiClient : repli backend & session
  DirectArco --> Telemetry : timings, X-Cache, mode Direct
  MapEngine --> Telemetry : événements dataloading / idle
  ApiClient --> Telemetry : timings STAC/GeoArrow, erreurs
}

package "Backend Python >= 3.10 (FastAPI + Uvicorn)" {
  interface "REST API /api/v1/*\n(+ Server-Timing, X-Cache)" as RestAPI

  [API Routers\n(catalogs, tiles, vectors,\nmosaics, presets, session)] as Routers
  [Catalogs Service\n(STAC Connectors + next_link)] as Catalogs
  [Mosaics Service\n(Async Batched Mosaics)] as Mosaics
  [ARCO Engine\n(COG Pool, Zarr v2/v3 Sharded,\nGeoParquet + Overture OSM 3D,\nDEM Terrarium)] as Arco
  [Security & Credentials\n(SSRF Guard, Session Vault,\nTLS/CA ASCII Bootstrap)] as Security
  [Infra\n(CacheStore LRU, Telemetry MW,\nStructured Logging)] as Infra

  interface "CatalogConnector\n(Protocol)" as ICat
  interface "RasterReader\n(Protocol)" as IRaster
  interface "VectorReader\n(Protocol)" as IVec
  interface "CacheStore\n(Protocol)" as ICache

  RestAPI -down- Routers
  Catalogs -up- ICat
  Arco -up- IRaster
  Arco -up- IVec
  Infra -up- ICache

  Routers --> ICat
  Routers --> Mosaics
  Routers --> IRaster
  Routers --> IVec
  Routers --> Security
  Routers --> Infra

  Mosaics --> ICat : résolution / signature assets
  Mosaics --> IRaster : lecture & rendu tuiles
  Mosaics --> ICache

  Catalogs --> Security : validation URL & credentials
  Catalogs --> ICache

  Arco --> Security : validation URL & credentials
  Arco --> ICache
}

cloud "Services externes & Stockage Objet" {
  [AWS Element84\nEarth Search STAC] as E84
  [Microsoft Planetary Computer\nSTAC + SAS API] as MPC
  [Copernicus CDSE &\nEOPF STAC] as CDSE
  [Stockage Objet ARCO\n(HTTP/S3/Azure Blob:\nCOG, Zarr, GeoParquet)] as ObjStore
  [Fonds cartographiques\n(OSM, Esri, Topo, Carto)] as Basemaps
}

ApiClient --> RestAPI : HTTP/JSON, PNG/WebP,\nArrow IPC
MapEngine --> Basemaps : XYZ / Vector styles
Catalogs --> E84 : STAC API
Catalogs --> MPC : STAC API + SAS Token
Catalogs --> CDSE : STAC API (+ OAuth2 opt.)
Arco --> ObjStore : HTTP Range / Chunks / RowGroups
@enduml
```
