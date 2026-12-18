# Conception logicielle — Portail de visualisation de données satellites

Ce dossier regroupe la modélisation, l'architecture modulaire, les contrats d'interfaces, les diagrammes PlantUML et les décisions d'architecture (ADR) répondant aux spécifications définies dans `specs/`.

## 1. Cartographie des documents de conception

| Document | Contenu | Specs couvertes |
| :--- | :--- | :--- |
| [01-architecture-globale.md](./01-architecture-globale.md) | Contexte, découpage fonctionnel backend/frontend, responsabilités des modules et vue composants | `EX-F-*`, `EX-NF-*`, `EX-V-*` |
| [02-contrats-et-api.md](./02-contrats-et-api.md) | Interfaces Python (`typing.Protocol`), modèles Pydantic v2, API REST `/api/v1/*`, contrats TypeScript, sécurité et télémétrie HTTP | `EX-D-*`, `EX-M-*`, `EX-NF-*` |
| [03-moteur-arco-et-3d.md](./03-moteur-arco-et-3d.md) | Pipelines de lecture partielle COG, Zarr/GeoZarr EOPF, GeoParquet/GeoArrow, mosaïques virtuelles, gestion des overviews et MNT 3D Terrarium | `EX-D-06..30`, `EX-V-07..19`, `SC-01..05` |
| [04-adr-compromis-et-risques.md](./04-adr-compromis-et-risques.md) | ADR structurants, alternatives écartées, matrice des risques et plan d'implémentation incrémental | Transversal |
| [components-overview.puml](./components-overview.puml) | Diagramme de composants PlantUML (frontières fonctionnelles, interfaces fournies/requises, dépendances) | Architecture globale |
| [sequence-tile-and-telemetry.puml](./sequence-tile-and-telemetry.puml) | Diagramme de séquence PlantUML (requête STAC, tuilage ARCO avec overviews/cache et télémétrie bandeau inférieur) | Flux critiques & `US-PERF-*` |

## 2. Arborescence cible du dépôt

Conformément à `AGENTS.md` (`src/`, `test/`, `doc/`, `specs/`, `design/`), l'organisation cible du code et des artefacts est la suivante :

```text
.
├── AGENTS.md
├── pyproject.toml                  # Configuration Python (dépendances, ruff, mypy, pytest)
├── docker-compose.yml              # Lancement unifié backend + frontend
├── specs/                          # Spécifications fonctionnelles et User Stories
├── design/                         # Conception, ADR et diagrammes PlantUML (.puml)
├── doc/                            # Documentation Markdown générée (MkDocs)
│   ├── mkdocs.yml
│   └── ...
├── src/
│   ├── backend/
│   │   └── satviewer/              # Package Python principal (>= 3.10)
│   │       ├── __init__.py         # Bootstrap TLS (truststore + CA ASCII Windows) avant GDAL
│   │       ├── main.py             # Point d'entrée FastAPI, montage API + frontend statique
│   │       ├── config.py           # Settings, catalogues STAC, fonds, exemples SC-01..05, tuning GDAL
│   │       ├── api/                # Couche HTTP (routers FastAPI minces + gestion erreurs)
│   │       │   ├── catalogs.py     # STAC + /sign + pagination next_link
│   │       │   ├── tiles.py        # Tuiles COG, Zarr v2/v3, MNT Terrarium, Point query
│   │       │   ├── vectors.py      # GeoParquet -> GeoArrow + OSM Buildings Overture
│   │       │   ├── mosaics.py      # Création / tuilage asynchrone des mosaïques virtuelles
│   │       │   ├── presets.py      # Exemples SC-01..05, fonds, palettes, presets SWIR/NDSI
│   │       │   └── session.py      # Credentials optionnels éphémères par session
│   │       ├── catalogs/           # Domaine STAC (Protocol CatalogConnector, EarthSearch, MPC SAS, CDSE/EOPF)
│   │       ├── arco/               # Domaine ARCO
│   │       │   ├── cog.py          # CogReader + pool LRU par thread + lecture multi-bandes parallèle
│   │       │   ├── zarr_reader.py  # ZarrReader v2/v3 multi-résolutions
│   │       │   ├── zarr_v3.py      # Lecteur natif GeoZarr v3 (sharding_indexed, Blosc/Zstd, HTTP Range)
│   │       │   ├── geoparquet.py   # GeoParquetReader (pruning row-group + filtre vectorisé PyArrow -> GeoArrow)
│   │       │   ├── osm_buildings.py# OsmBuildingsService (Overture Maps STAC 512 partitions -> GeoArrow)
│   │       │   └── rendering.py    # 12 palettes, évaluateur AST sûr, WebP/PNG rapide, Terrarium 3D
│   │       ├── mosaics/            # Domaine Mosaïque virtuelle (parallélisme lots/bandes, alias SWIR)
│   │       ├── security/           # Validation SSRF (POSIX/Windows), coffre éphémère de credentials
│   │       └── infra/              # Cache LRU abstrait (CacheStore), middleware Server-Timing/X-Cache
│   └── frontend/                   # Application web ES Modules natif (zéro build Node.js requis)
│       ├── index.html              # Layout 5 zones (onglets Exemples, STAC, OSM 3D, URL + bandeau bas)
│       ├── css/styles.css
│       └── js/
│           ├── app.js              # Contrôleur UI (pagination STAC, mosaïques, RAZ couches, OSM 3D, SWIR/NDSI)
│           ├── api.js              # Client HTTP Direct-First STAC, AbortController, télémétrie
│           ├── directArco.js       # Protocoles cog-direct://, dem-direct:// (geotiff.js), sat-tile://, WKB/GeoArrow
│           ├── mapEngine.js        # MapLibre GL JS (512px WebP, terrain 3D, globe) + deck.gl (emprises, OSM 3D)
│           └── telemetry.js        # Collecteur métriques (fenêtres 20/100, P95, Direct vs Backend, Vue idle)
└── test/
    ├── conftest.py                 # Fixtures ARCO synthétiques hors ligne (COG, DEM, Zarr EOPF, GeoParquet)
    ├── unittests/                  # Tests unitaires isolés
    ├── integration/                # Tests d'intégration API FastAPI & contrats UI
    └── validation/                 # Scénarios d'acceptation SC-01..SC-07 (+ marqueur online)
```

## 3. Plan d'implémentation incrémental

L'implémentation dans `src/` sera menée en **6 incréments livrables et testables** (aucune écriture de code avant validation de cette conception) :

1. **Incrément 1 — Socle Backend + Frontend + Télémétrie** : squelette FastAPI (`/health`, config, SSRF, cache LRU, middleware `Server-Timing`/`X-Cache`), SPA React/Vite/MapLibre avec fonds cartographiques (dont OSM) et bandeau inférieur de latence (`US-PERF-01..04`).
2. **Incrément 2 — Domaine STAC & Découverte** : connecteurs Element84, Planetary Computer (signature SAS) et CDSE/EOPF, recherche `/search` + sélection directe + affichage des emprises interactives (`EX-F-05..12`, `EX-D-01..05`).
3. **Incrément 3 — Moteur COG & Symbologie** : tuilage COG (`rio-tiler`), overviews automatiques + garde-fou `minzoom`, RGB/NDVI/colormaps, point query et exemple `SC-01` Sentinel-2 L2A.
4. **Incrément 4 — MNT 3D & Mosaïques** : encodage Terrarium à la volée, terrain 3D MapLibre + exagération verticale + hillshade (`SC-03`), registre et tuilage de mosaïques virtuelles (`SC-04`).
5. **Incrément 5 — Moteur Zarr / GeoZarr EOPF** : introspection arborescente Zarr v2/v3, détection multi-résolutions (`multiscales` / `r60m`-`r20m`-`r10m`), tuilage par chunks et exemple `SC-02` Copernicus EOPF.
6. **Incrément 6 — GeoParquet / GeoArrow (`deck.gl` / `lonboard`), Documentation & Packaging** : lecture GeoParquet avec pruning spatial → GeoArrow IPC → `@geoarrow/deck.gl-layers` (`SC-05`), tests hors ligne/en ligne (`test/`), documentation MkDocs (`doc/`) et `docker-compose.yml`.
