# 03 — Spécifications de visualisation 2D/3D et d'interface utilisateur

## 1. Principes d'ergonomie et d'interface utilisateur (`EX-V-01` à `EX-V-06`)

L'interface doit privilégier la **carte plein écran** (au moins 75 % de la surface visible en usage normal) avec des panneaux latéraux repliables et non bloquants.

| ID | Exigence |
| :--- | :--- |
| `EX-V-01` | L'interface web est organisée autour de cinq zones principales : (1) **canevas cartographique 2D/3D plein écran**, (2) **panneau latéral gauche** à 4 onglets (**Exemples**, **STAC**, **OSM 3D**, **URL**), (3) **panneau gestionnaire de couches & symbologie** (repliable, avec bouton global **`RAZ couches`**), (4) **barre d'outils flottante** (bascule 2D/3D, Globe, bascule **`Emprises`**, sélecteur de fond de carte, outil d'inspection, dessin **`BBOX`**, export/import JSON, paramètres), et (5) **bandeau inférieur de statut et de performances** affichant les coordonnées/zoom ainsi que les statistiques de latence et de temps de chargement (`06-statistiques-latence-et-chargement.md`). |
| `EX-V-02` | Les opérations réseau asynchrones (requête STAC, introspection Zarr, chargement de tuiles) doivent afficher des **indicateurs de chargement** non bloquants et des messages d'erreur clairs en cas d'échec (avec possibilité de réessayer). |
| `EX-V-03` | L'interface doit indiquer visuellement lorsqu'une couche n'est pas encore rendue parce que le niveau de zoom courant est hors de sa plage valide (`minzoom`/`maxzoom`) et proposer un bouton « Zoomer sur la couche ». |
| `EX-V-04` | Les paramètres de symbologie (bandes, min/max, colormap, opacité) doivent offrir un retour visuel rapide avec *debouncing* pour éviter de saturer le backend lors de l'ajustement d'un curseur. |
| `EX-V-05` | L'interface doit être utilisable sur des écrans de bureau standards (`>= 1280x720`) dans les navigateurs modernes (Chrome, Firefox, Edge récents) supportant WebGL 2. |
| `EX-V-06` | Un panneau de paramètres doit permettre d'ajouter un catalogue STAC personnalisé et, de façon optionnelle, de renseigner des credentials de session (CDSE, Planetary Computer, S3) avec indicateur de statut de connexion. |

---

## 2. Moteur cartographique 2D (`EX-V-07` à `EX-V-11`)

Le rendu cartographique s'appuie sur **MapLibre GL JS** et **deck.gl** (superposés en mode synchronisé / *interleaved* via `@deck.gl/mapbox` / `MapboxOverlay`).

| ID | Exigence |
| :--- | :--- |
| `EX-V-07` | **MapLibre GL JS** assure la gestion de la caméra (pan, zoom, rotation, inclinaison), des fonds cartographiques (raster et vectoriels), du terrain 3D et des sources de tuiles raster standards. |
| `EX-V-08` | **deck.gl** assure le rendu haute performance des couches vectorielles volumineuses (**GeoParquet / GeoArrow**, emprises STAC) et des couches analytiques ou tuilées avancées nécessitant une personnalisation GPU/WebGL. |
| `EX-V-09` | **Stratégie Direct-First & tuilage optimisé** : la couche cartographique JavaScript lit les données en direct depuis le navigateur sans passer par le serveur de tuiles à chaque fois que le format et CORS le permettent (requêtes STAC directes, protocoles MapLibre `cog-direct://` et `dem-direct://` via `geotiff.js`, flux binaire GeoArrow dans deck.gl). Lorsque le backend Python est sollicité (reprojection UTM, expressions multi-bandes, Zarr EOPF, mosaïques), les tuiles raster sont servies en **`512×512` WebP** (et `256×256` PNG sans perte pour le MNT Terrarium). |
| `EX-V-10` | Les couches vectorielles GeoParquet doivent supporter le rendu fluide de plusieurs dizaines de milliers d'entités (points, lignes, polygones) via des buffers binaires Arrow/GeoArrow (`@geoarrow/deck.gl-layers` ou équivalent deck.gl) avec survol et clic interactifs. |
| `EX-V-11` | L'ordre d'empilement défini par l'utilisateur dans le gestionnaire de couches doit être respecté de façon cohérente entre couches MapLibre et couches deck.gl (mode `interleaved: true` lorsque supporté). |

---

## 3. Visualisation 3D et MNT (`EX-V-12` à `EX-V-19`)

L'affichage 3D est une exigence clé, illustrée notamment par le rendu d'un **MNT (Modèle Numérique de Terrain) en 3D**.

| ID | Exigence |
| :--- | :--- |
| `EX-V-12` | L'utilisateur doit pouvoir basculer à tout moment entre la **vue 2D** (nadir, `pitch = 0°`) et la **vue 3D** (caméra inclinée `pitch` jusqu'à `80–85°`, orientation `bearing` libre à la souris ou via boussole). |
| `EX-V-13` | Le portail doit permettre d'activer une source d'**élévation / terrain 3D** à partir d'un MNT ARCO (ex. **Copernicus DEM GLO-30 COG** issu d'un catalogue STAC ou d'une URL COG/Zarr d'altitude) converti à la volée par le backend en tuiles d'élévation encodées (**Terrarium** ou **Mapbox Terrain-RGB**). |
| `EX-V-14` | Le portail doit proposer un **MNT 3D par défaut** activable en un clic (ex. Copernicus DEM GLO-30) ainsi que la possibilité de définir n'importe quelle couche MNT chargée comme source de relief 3D. |
| `EX-V-15` | L'utilisateur doit pouvoir régler en temps réel le **facteur d'exagération verticale** du relief (ex. de `0.5x` à `5.0x`, défaut `1.0x` ou `1.5x`). |
| `EX-V-16` | En mode 3D, les fonds cartographiques et les couches raster ARCO (COG Sentinel-2, Zarr EOPF, mosaïques) doivent être **drapés sur le relief 3D**. |
| `EX-V-17` | Le MNT lui-même doit pouvoir être affiché simultanément en relief 3D **et** en rendu visuel colorisé (palette hypsométrique / élévation) et/ou avec **ombrage topographique (hillshade)** calculé côté client (couche `hillshade` MapLibre) ou backend. |
| `EX-V-18` | Les couches vectorielles (GeoParquet, emprises STAC) doivent rester lisibles en mode 3D (drapage sur le terrain ou extrusion 3D optionnelle basée sur un attribut numérique, ex. hauteur de bâtiment). |
| `EX-V-19` | Un mode **globe 3D** (projection `globe` MapLibre) peut être proposé en complément de la projection Mercator 3D pour la navigation à l'échelle mondiale. |

---

## 4. Outils de symbologie et d'inspection (`EX-V-20` à `EX-V-24`)

| ID | Exigence |
| :--- | :--- |
| `EX-V-20` | Des préréglages de rendu (*presets*) doivent être proposés pour Sentinel-2 L2A (scène unique et mosaïque) : **Vraies couleurs (Visual / RGB)**, **Fausses couleurs infrarouge (NIR-R-G)**, **NDVI**, **NDWI**, **NDSI (Indice Neige Green/SWIR1)** et **3 compositions fausses couleurs SWIR neige** (`Red/Green/SWIR1`, `SWIR1/NIR/Red`, `SWIR2/NIR/Red`). |
| `EX-V-21` | Au moins 10 palettes de couleurs scientifiques standards (ex. `viridis`, `plasma`, `inferno`, `terrain`, `rdylgn`, `coolwarm`, `blues`, `greys`...) doivent être disponibles pour le rendu mono-bande / mono-variable. |
| `EX-V-22` | L'outil d'étirement de contraste doit proposer un calcul automatique basé sur les statistiques de l'asset ou de la zone visible (ex. percentiles `2 % – 98 %`) en plus de la saisie manuelle `min / max`. |
| `EX-V-23` | L'inspecteur au clic doit afficher une infobulle ou un panneau dédié contenant : coordonnées `(lat, lon)`, altitude MNT (si disponible), valeurs numériques brutes par bande/variable des couches rasters actives, et tableau clé/valeur des attributs d'une entité GeoParquet. |
| `EX-V-24` | Une barre d'échelle métrique, l'affichage temps réel des coordonnées du curseur et le niveau de zoom courant doivent être visibles en permanence sur la carte. |
| `EX-V-25` | Un bandeau compact fixé en bas de l'écran (avec tiroir détaillé dépliable) doit afficher en temps réel les statistiques de latence et de temps de chargement (STAC, tuiles ARCO, chargement de vue, cache hit/miss, requêtes en cours et erreurs), conformément à `06-statistiques-latence-et-chargement.md`. |
