# Spécifications du projet — Portail de visualisation de données satellites

## 1. Vision et objectif

Ce projet vise à concevoir et réaliser un **portail web de visualisation de données satellites** hébergées sur du stockage objet (HTTP/S3/Blob) et indexées dans des catalogues **STAC** (*SpatioTemporal Asset Catalog*).

L'application repose sur une architecture **portail web JavaScript/TypeScript + backend Python** permettant :
- de découvrir et sélectionner des données satellites depuis plusieurs catalogues STAC pré-branchés ou personnalisés ;
- d'afficher à la volée des données **ARCO** (*Analysis-Ready, Cloud-Optimized*) aux formats **COG**, **Zarr / GeoZarr** et **GeoParquet** sans téléchargement préalable complet ;
- de composer des vues multi-couches (fonds cartographiques, rasters, vecteurs, mosaïques) en **2D et en 3D** ;
- d'exploiter nativement les **niveaux d'overviews / pyramides multi-résolutions** pour garantir une navigation fluide à toutes les échelles.

## 2. Périmètre

### Inclus dans le périmètre (In-Scope)
- Portail web interactif 2D/3D basé sur **MapLibre GL JS** et **deck.gl**.
- Backend **Python** assurant le proxying/agrégation STAC, la signature d'URLs (ex. Planetary Computer), le tuilage dynamique des rasters ARCO (COG, Zarr/GeoZarr), le mosaïquage virtuel et l'accès optimisé aux données GeoParquet (compatibilité écosystème GeoArrow / **lonboard**).
- Connexion par défaut à trois catalogues STAC majeurs : **AWS Element84 (Earth Search)**, **Microsoft Planetary Computer** et **Copernicus Data Space Ecosystem (CDSE / EOPF)**.
- Accès public sans authentification par défaut, avec configuration **optionnelle** de credentials (tokens OAuth2, clés S3, clés API) pour les ressources protégées.
- Support des fonds cartographiques multiples (dont **OpenStreetMap**).
- Jeux d'exemples et scénarios de validation couvrant Sentinel-2 L2A COG, échantillons Zarr Copernicus EOPF, MNT en 3D et mosaïque de produits adjacents.

### Hors périmètre initial (Out-of-Scope v1)
- Gestion complète multi-utilisateurs (comptes persistants, rôles/permissions, base de données utilisateurs).
- Traitement géospatial lourd persistant côté serveur (pipelines batch de production, export de gros produits retransformés).
- Édition/numérisation de données vectorielles ou écriture dans les catalogues STAC.
- Hébergement propre d'un stockage objet de données satellites (le portail consomme des données distantes existantes).

## 3. Organisation des spécifications

| Document | Contenu | Préfixe d'exigences |
| :--- | :--- | :--- |
| [01-exigences-fonctionnelles.md](./01-exigences-fonctionnelles.md) | Cas d'usage, gestion des couches, fonds de carte, recherche STAC, mosaïques, état de session | `EX-F-*` |
| [02-donnees-arco-et-stac.md](./02-donnees-arco-et-stac.md) | Catalogues STAC, formats ARCO (COG, Zarr, GeoZarr, GeoParquet), overviews, mosaïquage, accès & credentials | `EX-D-*` |
| [03-visualisation-2d-3d-et-ui.md](./03-visualisation-2d-3d-et-ui.md) | Interface utilisateur, moteur 2D/3D (MapLibre + deck.gl), rendu MNT 3D, symbologie et inspection | `EX-V-*` |
| [04-exigences-techniques-et-non-fonctionnelles.md](./04-exigences-techniques-et-non-fonctionnelles.md) | Stack Python/JS, performance, sécurité, résilience, tests, documentation et structure du dépôt | `EX-NF-*` |
| [05-criteres-acceptation-et-scenarios-test.md](./05-criteres-acceptation-et-scenarios-test.md) | Scénarios de validation de référence (Sentinel-2 COG, EOPF Zarr, MNT 3D, mosaïque, GeoParquet) | `SC-*` |
| [06-statistiques-latence-et-chargement.md](./06-statistiques-latence-et-chargement.md) | Bandeau inférieur de télémétrie, métriques de latence et temps de chargement (User Stories) | `EX-M-*`, `US-PERF-*` |

## 4. Glossaire

| Terme | Définition |
| :--- | :--- |
| **ARCO** | *Analysis-Ready, Cloud-Optimized* : données prêtes à l'analyse et structurées pour des lectures partielles efficaces depuis un stockage objet (HTTP Range Requests). |
| **COG** | *Cloud Optimized GeoTIFF* : fichier GeoTIFF tuilé intérieurement et doté d'overviews permettant le streaming partiel par HTTP. |
| **Zarr / GeoZarr** | Format de stockage de tableaux multidimensionnels découpés en chunks sur stockage objet ; GeoZarr ajoute les conventions géospatiales (CRS, coordonnées, pyramides multi-échelles). |
| **GeoParquet** | Format tabulaire colonnaire basé sur Apache Parquet intégrant des colonnes géométriques et métadonnées spatiales (bbox, CRS). |
| **STAC** | *SpatioTemporal Asset Catalog* : standard JSON/API d'indexation de données géospatiales (Catalog, Collection, Item, Asset, API Search). |
| **Overview** | Version sous-échantillonnée (pyramide multi-résolution) d'un jeu de données raster permettant un affichage rapide aux faibles niveaux de zoom sans lire la pleine résolution. |
| **MNT / DEM** | Modèle Numérique de Terrain / *Digital Elevation Model* : grille d'altitudes utilisée notamment pour le rendu du relief en 3D. |
| **EOPF** | *Earth Observation Processing Framework* : cadre de modernisation des produits Copernicus (Sentinel) vers des formats cloud-natifs, notamment Zarr/GeoZarr. |
| **Mosaïque** | Assemblage virtuel à la volée de plusieurs items/tuiles satellites adjacents ou recouvrants affichés comme une couche cartographique unifiée. |

## 5. Traçabilité avec le cahier des charges initial (`AGENTS.md`)

| Exigence `AGENTS.md` | Documents de spécification |
| :--- | :--- |
| Technologies Python et JavaScript (Application web) | `04-exigences-techniques-et-non-fonctionnelles.md` |
| Fonds cartographiques multiples (dont OpenStreetMap) | `01-exigences-fonctionnelles.md`, `03-visualisation-2d-3d-et-ui.md` |
| Catalogues STAC par défaut (AWS Element84, Planetary Computer, CDSE) | `01-exigences-fonctionnelles.md`, `02-donnees-arco-et-stac.md` |
| Données ARCO : COG, GeoZarr, Zarr, GeoParquet | `02-donnees-arco-et-stac.md`, `03-visualisation-2d-3d-et-ui.md` |
| Sélection directe dans une liste d'items STAC ou par requête STAC | `01-exigences-fonctionnelles.md`, `02-donnees-arco-et-stac.md` |
| Gestion des niveaux d'overview | `02-donnees-arco-et-stac.md`, `03-visualisation-2d-3d-et-ui.md` |
| Affichage 3D | `03-visualisation-2d-3d-et-ui.md`, `05-criteres-acceptation-et-scenarios-test.md` |
| Statistiques de latence et temps de chargement en bas de l'écran | `03-visualisation-2d-3d-et-ui.md`, `04-exigences-techniques-et-non-fonctionnelles.md`, `06-statistiques-latence-et-chargement.md`, `05-criteres-acceptation-et-scenarios-test.md` |
| Lecture directe JavaScript sans serveur de tuiles dès que possible | `02-donnees-arco-et-stac.md`, `03-visualisation-2d-3d-et-ui.md`, `04-exigences-techniques-et-non-fonctionnelles.md`, `06-statistiques-latence-et-chargement.md` |
| Réutilisation `lonboard`, `deck.gl`, `maplibre` | `03-visualisation-2d-3d-et-ui.md`, `04-exigences-techniques-et-non-fonctionnelles.md` |
| Cas de test : Sentinel-2 COG, Zarr EOPF, MNT 3D, Mosaïque Pyrénées SWIR, Bâtiments OSM GeoParquet | `05-criteres-acceptation-et-scenarios-test.md` |
