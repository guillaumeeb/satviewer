# 04 — Décisions d'architecture (ADR), compromis et risques

## 1. Décisions d'architecture structurantes (ADR)

### ADR-01 — Backend Python unifié FastAPI + `rio-tiler` / `xarray` (plutôt que TiTiler externe séparé)
- **Décision :** Construire un unique service backend Python **FastAPI** (`satviewer`) intégrant directement `rio-tiler` (qui est le moteur sous-jacent de TiTiler), `xarray`/`zarr`, `pystac-client` et `pyarrow`/`duckdb`.
- **Avantages :**
  - Un seul processus à déployer et débugger en local (Windows/Linux/macOS) et en conteneur.
  - Partage direct du coffre de credentials session, de la protection SSRF, du `CacheStore` et du middleware `Server-Timing`/`X-Cache` entre STAC, COG, Zarr, Mosaïques et GeoParquet.
  - Contrôle précis sur l'encodage Terrarium 3D et sur l'arborescence spécifique des produits **Copernicus EOPF Zarr**.
- **Inconvénients / Compromis :** Nécessite d'écrire quelques routers FastAPI (~150 lignes) au lieu de monter `titiler.core` tel quel.
- **Alternative écartée :** Déployer plusieurs microservices séparés (`titiler-pgstac` + `titiler-xarray` + API STAC + PostgreSQL) — jugé trop lourd (KISS/YAGNI) pour un portail autonome.

### ADR-02 — Frontend modulaire JavaScript (ESM natif + MapLibre GL JS + deck.gl) avec lecture ARCO directe prioritaire
- **Décision :** Implémenter le frontend web dans `src/frontend/` en **JavaScript ES Modules natif** (servi directement par FastAPI sans dépendance obligatoire à Node.js/build) autour de **MapLibre GL JS**, **deck.gl** (`MapboxOverlay` en mode `interleaved`), **`geotiff.js`** et **Apache Arrow / GeoArrow**.
- **Stratégie Direct-First (`AGENTS.md`) :** La couche cartographique JavaScript lit les données **en direct depuis le navigateur** sans passer par le serveur de tuiles Python à chaque fois que le format et CORS le permettent :
  - **Catalogues STAC** : appels `fetch` directs vers Element84 / Planetary Computer / EOPF (repli automatique vers `/api/v1/catalogs/*` si CORS bloqué ou credentials de session requis).
  - **COG & MNT 3D** : lecture partielle directe par HTTP Range Requests via `geotiff.js` et protocoles MapLibre personnalisés (`cog-direct://` et `dem-direct://` encodant Terrarium côté navigateur) avec sélection d'overviews interne ; bascule transparente vers `/api/v1/cog/tiles` ou `/api/v1/dem/tiles` si CORS, multi-assets complexes ou S3 privé l'imposent.
  - **Zarr / GeoZarr** : lecture directe des métadonnées et chunks lorsque le store est accessible en CORS sans codec natif complexe, avec bascule transparente vers `/api/v1/zarr/tiles` (Blosc/Zstd, reprojection UTM avancée, EOPF).
  - **GeoParquet** : transfert binaire **GeoArrow / Arrow IPC** rendu directement sur GPU par **deck.gl** (sans serveur de tuiles raster), avec module Python compatible **`lonboard`**.
- **Avantages :**
  - Exécutable immédiatement avec un simple environnement Python (`>= 3.10`), sans imposer Node.js.
  - Réduction drastique de la charge du backend pour les COG/MNT/STAC publics compatibles CORS, tout en mesurant dans le bandeau inférieur la latence **Direct JS vs Backend**.
- **Alternative écartée :** Frontend React/Vite imposant une chaîne Node.js/npm (non disponible sur le poste cible) ou routage 100 % serveur de tuiles.

### ADR-03 — Rendu MNT 3D via tuiles d'élévation Terrarium dynamiques
- **Décision :** Convertir à la volée les MNT ARCO (COG/Zarr) en tuiles PNG encodées **Terrarium** servies à la source `raster-dem` native de MapLibre GL JS.
- **Avantages :**
  - Drapage automatique de tous les fonds de carte, COG, Zarr et mosaïques sur le relief 3D sans shader personnalisé.
  - Exagération verticale instantanée côté GPU et couche `hillshade` native.
  - Précision verticale de ~4 mm sur l'intervalle $[-32768\text{ m}, +32768\text{ m}]$.
- **Inconvénients / Compromis :** Nécessite une bordure de 1 à 2 pixels lors de la lecture du MNT pour éviter les micro-coutures entre tuiles adjacentes.
- **Alternative écartée :** `TerrainLayer` deck.gl autonome (ne drape pas nativement les couches vectorielles/raster MapLibre).

### ADR-04 — Transport GeoParquet via GeoArrow IPC (compatibilité `lonboard`)
- **Décision :** Filtrer et projeter GeoParquet côté Python (`duckdb`/`pyarrow`) et renvoyer un flux binaire **GeoArrow / Arrow IPC** décodé côté frontend par `@geoarrow/deck.gl-layers`, tout en isolant le lecteur Python pour qu'il soit directement utilisable avec **`lonboard`**.
- **Avantages :**
  - Zéro sérialisation GeoJSON coûteuse en CPU/mémoire pour les grands jeux vectoriels.
  - Alignement direct avec la stack `lonboard` + `deck.gl` demandée dans `AGENTS.md`.
- **Inconvénients / Compromis :** Pour des fichiers GeoParquet de plusieurs millions de lignes à l'échelle mondiale, un plafond d'entités (`limit=50_000`) + filtrage sur la `bbox` courante s'impose (un basculement optionnel vers tuiles vectorielles MVT pourra être ajouté en v2 si nécessaire).

### ADR-05 — Cache mémoire LRU + TTL derrière un `Protocol CacheStore` (sans Redis obligatoire en v1)
- **Décision :** Utiliser un cache en mémoire thread-safe (LRU borné en taille mémoire + TTL par catégorie : tokens SAS, métadonnées STAC/Zarr, tuiles générées) caché derrière l'interface `CacheStore`.
- **Avantages :** Aucune dépendance d'infrastructure externe au démarrage ; tests unitaires triviaux ; passage ultérieur à Redis ou cache disque sans modifier les domaines métiers.
- **Inconvénients / Compromis :** Cache non partagé entre plusieurs workers Uvicorn (en v1 mono-processus multi-threads, totalement suffisant).

### ADR-06 — Télémétrie hybride : en-têtes `Server-Timing` / `X-Cache` + collecteur client
- **Décision :** Instrumenter les réponses HTTP backend via les standards `Server-Timing` et `X-Cache`, et agréger les statistiques côté navigateur dans un `TelemetryCollector` alimentant le bandeau inférieur.
- **Avantages :**
  - Zéro base de données ni endpoint de collecte additionnel ; coût négligeable (`< 1 ms`).
  - Mesure fidèle de la latence réelle perçue par l'utilisateur **et** de la décomposition backend/upstream/cache.
  - Support natif du repli `N/A` pour les fonds externes (OSM, etc.).
- **Limitation connue :** L'interception des tuiles chargées par MapLibre nécessite d'encapsuler le transport ou d'utiliser `addProtocol` / proxy `fetch` pour récupérer les en-têtes `Server-Timing` et `X-Cache` sur chaque tuile (à encapsuler proprement dans `src/frontend/src/map/tileTelemetryProtocol.ts`).

### ADR-07 — Optimisation des performances de tuilage (Pool GDAL par thread + parallélisme + `512px` WebP)
- **Décision :** Réutiliser les handles `rio-tiler` distants dans un cache LRU par thread (`_ThreadLocalReaderCache`), paralléliser les lectures multi-bandes (`ThreadPoolExecutor`) et les mosaïques (`anyio.to_thread` + `asyncio.gather`), régler GDAL (`GDAL_INGESTED_BYTES_AT_OPEN=65536`, `CPL_VSIL_CURL_CACHE_SIZE=256 Mo`, `GDAL_HTTP_MULTIPLEX=YES`) et servir les tuiles raster en **`512×512` WebP**.
- **Résultat mesuré :** Chargement de 5 tuiles Sentinel-2 `512px` en mosaïque réduit de ~200 s à **~4,9 s à froid** et **40 ms en cache chaud**.
- **Compromis :** Le MNT 3D Terrarium reste en `256×256` PNG sans perte afin de préserver l'encodage d'altitude exact au millimètre.

### ADR-08 — Bâtiments OSM 3D via Overture Maps GeoParquet 1.1 & bootstrap TLS Windows ASCII
- **Décision :** Connecter l'onglet **`OSM 3D`** au catalogue STAC public **Overture Maps** (`stac.overturemaps.org`, partitions Azure Blob GeoParquet 1.1) avec pré-filtrage vectorisé PyArrow sur la colonne `bbox`. Côté Windows/proxy d'entreprise, exporter les certificats `certifi` + OS (`ROOT`/`CA`) dans un fichier PEM en chemin ASCII (`%TEMP%\satviewer_ca_bundle.pem`) avant tout import de `rasterio` afin d'éviter l'erreur Schannel sur les chemins accentués.
- **Avantages :** Couverture mondiale (2,54 Md de bâtiments avec hauteurs réelles `height` en mètres) sans serveur vectoriel dédié, compatible `HTTP Range 206` même derrière proxy d'entreprise.

---

## 2. Analyse des risques et mitigations

| Risque | Impact | Probabilité | Mitigation prévue dès la conception |
| :--- | :--- | :--- | :--- |
| **Variabilité des stores Zarr / EOPF** (Zarr v2 vs v3, noms de groupes/coordonnées variables, absence de `multiscales`) | Élevé | Moyenne | Détection en cascade (GeoZarr `multiscales` → groupes EOPF `r60m/r20m/r10m` → niveau unique avec `minzoom` garde-fou) + fixtures de tests couvrant les 3 cas. |
| **Instabilité ou évolution d'endpoints STAC externes** (notamment CDSE / échantillons EOPF) | Moyen | Moyenne | Endpoints externalisés dans la configuration (`config.py` / YAML), isolation des erreurs par catalogue (`EX-NF-17`), tests unitaires 100 % hors ligne sur fixtures synthétiques. |
| **Blocage de la boucle `asyncio` par GDAL / Zarr** lors de 20+ requêtes de tuiles parallèles | Élevé | Moyenne | Exécution systématique des lectures I/O/CPU géospatiales dans un pool de threads borné + configuration GDAL HTTP multirange + `AbortController` côté client. |
| **Explosion mémoire / réseau sur raster sans overview** ou mosaïque trop large | Élevé | Moyenne | Calcul automatique de `minzoom`, plafonds configurables (`MAX_SOURCE_PIXELS_PER_TILE`, `MAX_ASSETS_PER_TILE`, `MAX_VECTOR_FEATURES`) et message UX clair (« Zoomer pour afficher »). |
| **Faille SSRF via URL directe** (`/cog/info?url=...`, `/zarr/tree?url=...`) | Critique | Faible | Garde `UrlSecurityGuard` appliquée à **chaque** point d'entrée acceptant une URL distante : validation schéma, résolution DNS et blocage des plages privées/loopback/link-local (désactivable uniquement par liste blanche explicite en test local). |
| **Fuite de credentials dans les logs ou URLs de tuiles** | Élevé | Faible | Transmission exclusive par en-tête `X-Session-Token` (via `transformRequest` MapLibre), filtrage des secrets dans le formateur de logs structurés, stockage éphémère en mémoire avec TTL. |
| **Installation native GDAL / `rasterio` sous Windows** | Moyen | Moyenne | Privilégier des versions avec *wheels* précompilés (`rasterio`, `pyarrow`, `duckdb`, `zarr`) sur Python 3.11/3.12 (`uv` / `pip`) et fournir un `docker-compose.yml` Linux clé en main. |
