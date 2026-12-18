# 02 — Spécifications des données ARCO et des catalogues STAC

## 1. Catalogues STAC pré-configurés (`EX-D-01` à `EX-D-05`)

Trois catalogues STAC majeurs doivent être branchés par défaut dans la configuration du portail, via des connecteurs normalisés côté backend Python.

| Catalogue | Endpoint STAC API de référence | Particularités d'accès & données clés |
| :--- | :--- | :--- |
| **AWS — Element84 Earth Search** | `https://earth-search.aws.element84.com/v1` | Accès public direct sans authentification. Collections majeures : `sentinel-2-l2a` (COG), `cop-dem-glo-30` (MNT COG), `landsat-c2-l2`. |
| **Microsoft Planetary Computer** | `https://planetarycomputer.microsoft.com/api/stac/v1` | API STAC publique, **signature SAS obligatoire** des URLs d'assets Azure Blob avant lecture (gratuite et anonyme via l'endpoint `sas/v1/token`, clé d'abonnement optionnelle pour quotas étendus). Collections : `sentinel-2-l2a`, `cop-dem-glo-30`, `landsat-c2-l2`, collections Zarr/GeoParquet. |
| **Copernicus Data Space Ecosystem (CDSE) & EOPF** | Catalogue STAC CDSE (`https://stac.dataspace.copernicus.eu/v1` ou endpoint actif configuré) + catalogue/échantillons publics **EOPF Zarr** (ex. `https://stac.core.eopf.eodc.eu` / assets S3 publics EOPF) | Accès public aux métadonnées STAC et aux échantillons EOPF Zarr ouverts ; authentification **optionnelle** (OAuth2 Bearer / clés S3 CDSE) requise pour certains produits opérationnels protégés. |

### Exigences STAC
| ID | Exigence |
| :--- | :--- |
| `EX-D-01` | Les trois catalogues ci-dessus doivent être pré-enregistrés et configurables via un fichier de configuration (YAML/JSON/env) sans modification du code source. |
| `EX-D-02` | Le backend doit abstraire les spécificités de chaque fournisseur (signature SAS automatique pour Planetary Computer, résolution d'URLs `s3://` vers HTTPS, pagination STAC universelle `next_link` couvrant `body.next` Element84, `body.token` MPC/EOPF et `page`/GET, et distinction explicite des assets non-ARCO tels que `.jp2` requester-pays). |
| `EX-D-03` | Le portail doit supporter l'ajout dynamique d'autres catalogues STAC conformes **STAC API v1.0+** (API de recherche `/search`) ainsi que des **catalogues STAC statiques** (navigation hiérarchique Catalog → Collection → Item JSON). |
| `EX-D-04` | Le backend doit détecter automatiquement les capacités d'un catalogue STAC via son endpoint `/conformance` (support de `item-search`, `filter`/CQL2, `sort`, `fields`) et adapter les contrôles de l'interface en conséquence. |
| `EX-D-05` | Pour les catalogues ou assets privés, le système doit permettre la fourniture optionnelle de credentials (variables d'environnement côté serveur ou configuration temporaire de session : clé API Planetary Computer, client/token OAuth2 CDSE, clés S3 `ACCESS_KEY`/`SECRET_KEY`/endpoint). |

---

## 2. Formats de données ARCO supportés

Le principe fondamental pour tous les formats ARCO est la **lecture partielle à la demande** (*lazy / range-request reading*) : le système ne doit jamais télécharger l'intégralité d'un produit satellite (pouvant dépasser plusieurs Go) pour l'afficher sur la carte s'il est possible de faire autrement.

### 2.1 COG — Cloud Optimized GeoTIFF (`EX-D-06` à `EX-D-10`)

| ID | Exigence |
| :--- | :--- |
| `EX-D-06` | Le backend doit lire les fichiers COG distants via HTTP Range Requests (ou S3) en s'appuyant sur les métadonnées internes (IFD, tuilage, système de coordonnées, nodata, statistiques/histogrammes). |
| `EX-D-07` | Le moteur de tuilage doit reprojeter à la volée les COG depuis leur CRS natif (ex. UTM `EPSG:32631`) vers le CRS cartographique d'affichage (`EPSG:3857` Web Mercator / `EPSG:4326`) en ne lisant que les tuiles sources intersectant la tuile demandée. |
| `EX-D-08` | Le moteur doit permettre de combiner plusieurs assets COG mono-bande d'un même item STAC (ex. `red` + `green` + `blue`, ou `B04` + `B03` + `B02` pour Sentinel-2 L2A) ainsi que des COG multi-bandes, et d'évaluer des expressions de bandes (ex. NDVI). |
| `EX-D-09` | Les valeurs `nodata` / masques d'alpha doivent être traitées proprement en transparence totale (pas de bordures noires autour des scènes satellites inclinées). |
| `EX-D-10` | Le service doit exposer un endpoint d'interrogation ponctuelle (`point query`) retournant les valeurs réelles (non quantifiées en 8 bits) des bandes à une coordonnée `(lon, lat)`. |

### 2.2 Zarr et GeoZarr (`EX-D-11` à `EX-D-16`)

| ID | Exigence |
| :--- | :--- |
| `EX-D-11` | Le backend doit lire les stores **Zarr v2 et Zarr v3** distants sur HTTP/HTTPS et S3 (y compris `zarr.json` consolidé Zarr v3 avec codec **`sharding_indexed`** + `blosc`/`zstd`/`gzip` lu par HTTP Range Requests sur l'index de shard puis les sous-chunks intersectants). |
| `EX-D-12` | Le lecteur doit supporter les conventions **GeoZarr** (`spatial:transform`, `spatial:bbox`, `spatial:shape`, `proj:code`, `multiscales.layout`) et **CF-Conventions** (`x`/`y` ou `lon`/`lat`, `grid_mapping` / `spatial_ref` / `_CRS`). |
| `EX-D-13` | Le lecteur doit supporter la structure hiérarchique des produits **Copernicus EOPF Zarr** (notamment `sentinel-2-l2a-zarr3` : pyramide 6 niveaux `r720m` à `r10m` sous `measurements/reflectance`, groupes `conditions`, métadonnées STAC/EOPF associées). |
| `EX-D-14` | Le backend doit exposer un endpoint d'introspection d'un store Zarr/GeoZarr retournant l'arborescence des groupes, les variables affichables, leurs dimensions, leurs niveaux de résolution disponibles, leur CRS et leur emprise géographique. |
| `EX-D-15` | Le tuilage dynamique d'une variable Zarr/GeoZarr ne doit charger que les chunks nécessaires à la tuile géographique demandée, après sélection des dimensions non spatiales (ex. `time`, `band`). |
| `EX-D-16` | La composition multi-variables (ex. RVB à partir de trois variables `b04`, `b03`, `b02` d'un même groupe Zarr EOPF) et les palettes mono-variable doivent être supportées de manière homogène avec les COG. |

### 2.3 GeoParquet (`EX-D-17` à `EX-D-21`)

| ID | Exigence |
| :--- | :--- |
| `EX-D-17` | Le portail doit permettre d'afficher des fichiers **GeoParquet** (v1.0+ / v1.1 avec métadonnées `geo` et colonnes bbox le cas échéant) hébergés en HTTP/S3 et référencés dans STAC ou chargés par URL directe. |
| `EX-D-18` | L'accès aux données GeoParquet doit exploiter le filtrage par **row groups** (pruning spatial via bbox quand disponible), le **pré-filtrage vectorisé PyArrow sur la colonne struct `bbox`** avant décodage WKB et la **projection de colonnes**. |
| `EX-D-19` | Le transfert vers le frontend doit privilégier un format binaire performant (**GeoArrow / Arrow IPC**), assurant la cohérence technologique avec **deck.gl** et l'écosystème **lonboard**. |
| `EX-D-20` | Tous les types géométriques standards (Point, MultiPoint, LineString, MultiLineString, Polygon, MultiPolygon) et la reprojection automatique vers WGS84 (`EPSG:4326`) doivent être pris en charge. |
| `EX-D-21` | Le schéma des colonnes (noms, types, min/max ou valeurs distinctes d'échantillon) doit être exposé à l'interface pour permettre le style thématique et l'inspection des attributs. |
| `EX-D-21b` | Le portail doit intégrer un connecteur dédié **Bâtiments OSM / Overture Maps** résolvant automatiquement les partitions GeoParquet 1.1 intersectant une emprise via le catalogue STAC public `stac.overturemaps.org` (garde-fou d'emprise `<= 0,45°`, streaming GeoArrow avec `height`, `num_floors`, `class`, `subtype`). |

---

## 3. Gestion des niveaux d'overview et multi-résolutions (`EX-D-22` à `EX-D-26`)

La gestion des overviews est une exigence structurante du projet pour garantir fluidité et sobriété réseau.

| ID | Exigence |
| :--- | :--- |
| `EX-D-22` | **COG** : Pour chaque requête de tuile au niveau de zoom `z`, le backend doit automatiquement sélectionner le niveau d'overview interne du COG le plus proche de la résolution cible de la tuile, évitant de décoder la pleine résolution aux faibles zooms. |
| `EX-D-23` | **Zarr / GeoZarr** : Lorsque le store contient une pyramide multi-échelles (convention `multiscales` GeoZarr/OME-NGFF ou groupes de résolutions EOPF `r60m`/`r20m`/`r10m` ou niveaux `0, 1, 2...`), le backend doit automatiquement sélectionner le niveau de pyramide adapté au niveau de zoom `z` demandé. |
| `EX-D-24` | **Fallback contrôlé** : Si un COG ou un Zarr ne possède pas d'overviews (ou pas assez de niveaux pour un zoom très éloigné), le système doit protéger le serveur contre les lectures excessives : limiter le zoom minimal d'affichage (`minzoom` calculé automatiquement) et avertir l'utilisateur dans l'interface (ex. « Zoomer pour afficher la donnée ») plutôt que de saturer la mémoire/bande passante. |
| `EX-D-25` | **GeoParquet** : Pour les jeux vectoriels volumineux, le système doit gérer le niveau de détail selon le zoom (filtrage spatial sur le viewport, limitation/échantillonnage ou agrégation/tuilage progressif au-delà d'un seuil configurable d'entités). |
| `EX-D-26` | **Observabilité** : Les métadonnées exposées pour une couche doivent indiquer les niveaux d'overviews/pyramides détectés ainsi que la plage de zooms recommandée (`minzoom`/`maxzoom`). |

---

## 4. Mosaïquage de produits adjacents (`EX-D-27` à `EX-D-30`)

| ID | Exigence |
| :--- | :--- |
| `EX-D-27` | Le backend doit pouvoir créer et servir une **mosaïque virtuelle** à partir d'une liste explicite d'items STAC (identifiants + catalogue) ou d'une requête STAC (Search/MosaicJSON), sans dupliquer ni fusionner physiquement les fichiers sources. |
| `EX-D-28` | Lors de la génération d'une tuile de mosaïque, seuls les assets dont l'emprise intersecte la tuile demandée doivent être interrogés. |
| `EX-D-29` | Le moteur de mosaïque doit remplir progressivement les pixels valides (en ignorant les pixels `nodata`) selon la stratégie de sélection choisie (ex. `first` après tri par date décroissante ou couverture nuageuse croissante, ou `highest`/`median` si configuré), afin d'éviter les zones noires aux bordures des tuiles adjacentes. |
| `EX-D-30` | Les overviews des items constitutifs doivent être utilisés conjointement dans la mosaïque, avec garde-fou sur le nombre maximal d'assets lus par tuile et un `minzoom` adapté aux faibles zooms. |
