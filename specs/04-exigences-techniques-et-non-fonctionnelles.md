# 04 — Exigences techniques et non-fonctionnelles

## 1. Contraintes de stack technologique (`EX-NF-01` à `EX-NF-05`)

| ID | Exigence |
| :--- | :--- |
| `EX-NF-01` | **Backend Python** : Développé en Python (>= 3.10) avec FastAPI + Uvicorn, Pydantic v2, `rio-tiler` / `rasterio`, `zarr` + lecteur natif Zarr v3 `sharding_indexed` (`numcodecs`), `pyarrow` + `shapely`, `pystac` et `truststore` (support des certificats racine OS / proxies d'entreprise). |
| `EX-NF-02` | **Frontend JavaScript** : Application web modulaire en **ES Modules natif** (servie directement par FastAPI sans dépendance obligatoire à Node.js) reposant sur **MapLibre GL JS**, **deck.gl**, **`geotiff.js`** (lecture COG/DEM directe navigateur) et **Apache Arrow**. |
| `EX-NF-03` | **Interopérabilité `lonboard` / GeoArrow** : Le traitement et le transport des données GeoParquet côté Python et JavaScript doivent s'appuyer sur **Apache Arrow / GeoArrow** (formats et conventions partagés avec `lonboard` et `@geoarrow/deck.gl-layers`), permettant également de réutiliser les modules Python de chargement/filtrage de données dans des notebooks `lonboard` si souhaité. |
| `EX-NF-04` | **Séparation claire API / UI** : Toutes les fonctionnalités backend doivent être exposées via une API HTTP REST documentée automatiquement (OpenAPI / Swagger) afin de faciliter les tests fonctionnels et la réutilisabilité. |
| `EX-NF-05` | **Respect de la structure du dépôt** définie dans `AGENTS.md` : `src/` (code source backend et frontend), `test/` (tests unitaires et fonctionnels), `doc/` (documentation Markdown générée), `specs/` (spécifications), `design/` (modélisation et conception). |

---

## 2. Performance et scalabilité (`EX-NF-06` à `EX-NF-11`)

| ID | Exigence |
| :--- | :--- |
| `EX-NF-06` | **Lecture partielle privilégiée** : L'affichage d'un produit COG, Zarr/GeoZarr ou GeoParquet distant doit reposer sur des lectures partielles (HTTP Range Requests / chunking / row-group pruning) chaque fois que le format et le stockage le permettent, en évitant tout téléchargement intégral inutile. |
| `EX-NF-07` | **Temps de réponse des tuiles** : Une tuile raster issue d'un COG ou d'un Zarr correctement optimisé (avec overviews, réseau nominal) doit être servie en **< 2 s** à froid et **< 150 ms** depuis le cache. |
| `EX-NF-08` | **Mise en cache multi-niveaux** : Le backend doit implémenter un cache mémoire/LRU (configurable, extensible vers Redis/disque) pour les métadonnées STAC, les tokens SAS signés (dans la limite de leur durée de validité), les headers COG/Zarr (`.zmetadata`/`zarr.json`) et les tuiles générées ; les réponses HTTP doivent inclure des en-têtes `Cache-Control` / `ETag` appropriés. |
| `EX-NF-09` | **Fluidité d'interaction** : Le déplacement (pan/zoom/tilt 3D) sur la carte doit viser **60 FPS** (minimum 30 FPS en mode 3D avec plusieurs couches actives) sur un poste de travail standard. |
| `EX-NF-10` | **Annulation des requêtes obsolètes** : Lors d'un zoom ou déplacement rapide, le client doit annuler les requêtes de tuiles ou d'API devenues hors viewport (`AbortController`) pour ne pas congestionner le backend. |
| `EX-NF-11` | **Concurrence et débit de tuiles** : Le backend doit exécuter toutes les lectures géospatiales bloquantes (y compris mosaïques) hors de la boucle `asyncio` (`anyio.to_thread`), paralléliser les lectures multi-bandes et les lots d'items de mosaïques, réutiliser les connexions/handles GDAL via un pool LRU par thread, et utiliser des tuiles `512×512` WebP pour charger 5 tuiles Sentinel-2 en quelques secondes à froid (et `< 100 ms` en cache chaud). |

---

## 3. Sécurité et gestion des credentials (`EX-NF-12` à `EX-NF-16`)

| ID | Exigence |
| :--- | :--- |
| `EX-NF-12` | **Protection SSRF** : Le backend agissant comme proxy/lecteur d'URLs distantes doit valider les schémas autorisés (`https://`, `http://` si autorisé en config, `s3://`), bloquer les adresses réseaux privées/loopback/métadonnées cloud (`127.0.0.0/8`, `10.0.0.0/8`, `169.254.169.254`, etc.) par défaut, avec liste blanche configurable pour les tests locaux. |
| `EX-NF-13` | **Gestion sûre des secrets** : Aucun token, clé S3 ou mot de passe ne doit être codé en dur dans le dépôt, journalisé dans les logs serveur ou exposé dans les URLs de tuiles côté client. |
| `EX-NF-14` | **Credentials optionnels** : Les credentials fournis côté serveur passent par des variables d'environnement (`.env` non versionné) ; ceux fournis optionnellement par l'utilisateur pour une session transitent uniquement par en-têtes HTTP sécurisés ou identifiant de session éphémère en mémoire serveur. |
| `EX-NF-15` | **CORS** : La politique CORS du backend doit être strictement configurable (origine du frontend autorisée). |
| `EX-NF-16` | **Limitation des ressources** : Des garde-fous doivent encadrer les requêtes coûteuses (taille max d'une tuile, nombre max d'assets par mosaïque, timeout réseau configurable par catalogue/source, taille max d'une réponse GeoParquet). |

---

## 4. Résilience, observabilité et maintenabilité (`EX-NF-17` à `EX-NF-21`)

| ID | Exigence |
| :--- | :--- |
| `EX-NF-17` | **Tolérance aux pannes externes** : L'indisponibilité ou la lenteur d'un catalogue STAC externe ne doit pas empêcher le portail de démarrer ni d'utiliser les autres catalogues ou sources directes. |
| `EX-NF-18` | **Journalisation structurée et télémétrie HTTP** : Le backend doit produire des logs structurés (niveau configurable : INFO/DEBUG/ERROR) incluant les temps de réponse, les hit/miss de cache et les erreurs de lecture distante (sans fuite de secrets), et exposer dans ses réponses HTTP les en-têtes `Server-Timing` et `X-Cache` (autorisés via `Access-Control-Expose-Headers`) afin d'alimenter le bandeau de performances du frontend (`06-statistiques-latence-et-chargement.md`). |
| `EX-NF-19` | **Endpoint de santé** : Le backend doit exposer un endpoint `/health` permettant de vérifier son bon fonctionnement et la version déployée. |
| `EX-NF-20` | **Qualité et tests (`test/`)** : Le projet doit inclure des tests unitaires (connecteurs STAC, lecture COG/Zarr/GeoParquet sur fixtures locales synthétiques ou mocks, logique d'overview et mosaïque) et des tests fonctionnels/d'intégration couvrant les 4 scénarios de référence. Les tests unitaires doivent pouvoir s'exécuter **hors ligne** en CI. |
| `EX-NF-21` | **Documentation générée (`doc/`)** : La documentation projet (guide utilisateur, guide d'installation, référence API et architecture) doit être rédigée en Markdown dans `doc/` et générable automatiquement en site statique (ex. MkDocs / Material for MkDocs). |

---

## 5. Portabilité et déploiement (`EX-NF-22` à `EX-NF-23`)

| ID | Exigence |
| :--- | :--- |
| `EX-NF-22` | Le projet doit pouvoir être lancé simplement en environnement de développement local (Windows, Linux, macOS) avec des commandes reproductibles (ex. gestionnaire Python `uv`/`poetry`/`pip` + `npm`/`pnpm`). |
| `EX-NF-23` | Une configuration de conteneurisation (Dockerfile / `docker-compose.yml`) doit permettre de démarrer l'ensemble backend + frontend en une commande. |
