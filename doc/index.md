# SatViewer — Portail de visualisation de données satellites

**SatViewer** est une application web (Python + JavaScript) permettant de découvrir, inspecter et visualiser en **2D et 3D** des données satellites cloud-natives (**ARCO** : COG, Zarr/GeoZarr, GeoParquet) indexées dans des catalogues **STAC**.

## Fonctionnalités clés

- **Catalogues STAC pré-branchés** : AWS Element84 Earth Search, Microsoft Planetary Computer (signature SAS automatique) et Copernicus Data Space Ecosystem (CDSE / échantillons EOPF Zarr), plus ajout de catalogues personnalisés.
- **Lecture directe navigateur prioritaire** : le client JavaScript interroge directement les catalogues STAC CORS-compatibles et lit les COG / MNT en HTTP Range Requests via `geotiff.js` sans passer par le serveur de tuiles whenever possible, avec bascule transparente vers le backend Python (reprojection UTM, expressions NDVI, Zarr EOPF, mosaïques).
- **Gestion native des overviews / pyramides** : sélection automatique des overviews COG et des niveaux multi-résolutions Zarr/EOPF (`r60m`/`r20m`/`r10m`) selon le niveau de zoom, avec garde-fou `minzoom`.
- **Visualisation 3D** : MNT converti à la volée en tuiles Terrarium 24 bits pour le terrain 3D MapLibre GL JS (exagération verticale temps réel, hillshade, drapage des images satellites, mode Globe).
- **GeoParquet → GeoArrow → deck.gl** : pruning spatial par row-group et transport binaire Apache Arrow IPC (compatible avec l'écosystème `lonboard`).
- **Télémétrie temps réel en bas d'écran** : bandeau permanent (`<= 36 px`) + tiroir dépliable affichant les latences STAC, moyenne/P95 des tuiles, temps complet de vue (`idle`), taux de cache `X-Cache`, part `Direct JS vs Backend` et erreurs réseau.

## Arborescence du projet

- `src/backend/satviewer/` : backend Python FastAPI (STAC, COG, Zarr/GeoZarr, GeoParquet, Mosaïques, SSRF & Credentials, Télémétrie).
- `src/frontend/` : portail web modulaire ES Modules (MapLibre GL JS, deck.gl, geotiff.js, Apache Arrow).
- `test/` : tests unitaires hors ligne (`unittests/`), d'intégration (`integration/`) et de validation (`validation/`).
- `specs/` : cahier des charges et User Stories.
- `design/` : architecture, ADR et diagrammes PlantUML.
- `doc/` : documentation Markdown générable avec MkDocs.
