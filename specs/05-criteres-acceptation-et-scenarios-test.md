# 05 — Critères d'acceptation et scénarios de validation

Ce document définit les scénarios de test fonctionnels permettant de valider la conformité du portail vis-à-vis de `AGENTS.md` et des spécifications `01` à `04`.

Les quatre premiers scénarios (`SC-01` à `SC-04`) correspondent directement aux cas de référence imposés par le cahier des charges.

---

## `SC-01` — Affichage d'un COG Sentinel-2 L2A avec gestion des overviews

**Objectif** : Valider la découverte STAC, la lecture partielle d'un COG multi-assets, la composition RGB/indices et l'utilisation des overviews.

- **Source de référence** : Catalogue *AWS Element84 Earth Search* (`sentinel-2-l2a`) centré sur la **tuile MGRS `31TCJ` au-dessus de Toulouse** (`bbox: [1.40, 43.58, 1.48, 43.63]`), ou *Microsoft Planetary Computer* (`sentinel-2-l2a`, validant en plus la signature SAS).
- **Étapes** :
  1. Ouvrir le portail avec le fond cartographique OpenStreetMap actif.
  2. Exécuter une requête STAC sur la collection `sentinel-2-l2a` (zone d'intérêt, période récente, `eo:cloud_cover < 15 %`) ou sélectionner l'exemple pré-configuré Sentinel-2 L2A.
  3. Vérifier l'affichage des emprises sur la carte et de la liste d'items avec aperçus.
  4. Ajouter un item en composition **Vraies couleurs (RGB)** (`red`, `green`, `blue` ou `visual`).
  5. Zoomer depuis une vue régionale (`z=8`) jusqu'à la pleine résolution (`z=14+`).
  6. Basculer le rendu vers un calcul d'indice **NDVI** avec palette `rdylgn`, puis ajuster l'opacité.
  7. Cliquer sur un pixel de l'image avec l'outil d'inspection.
- **Critères d'acceptation** :
  - La scène s'affiche proprement superposée à OpenStreetMap sans bordures noires (`nodata` transparent).
  - Les requêtes HTTP vers le COG utilisent des Range Requests et sélectionnent les overviews appropriés aux faibles zooms (vérifiable dans les logs/métadonnées de couche).
  - Le changement de style RGB → NDVI et d'opacité met à jour la carte sans recharger toute l'application.
  - L'inspecteur retourne les coordonnées et les valeurs numériques réelles des bandes au point cliqué.

---

## `SC-02` — Affichage Zarr / GeoZarr des samples Copernicus EOPF

**Objectif** : Valider l'introspection et le tuilage dynamique d'un produit Zarr/GeoZarr issu des échantillons Copernicus EOPF avec gestion multi-résolutions.

- **Source de référence** : Échantillon public **Copernicus EOPF GeoZarr v3** (`sentinel-2-l2a-zarr3` sur `stac.core.eopf.eodc.eu`, pyramide 6 niveaux `r720m` à `r10m`, `sharding_indexed` Blosc/Zstd) au-dessus de l'**Occitanie** (`bbox: [-0.3, 42.3, 4.8, 45.0]`).
- **Étapes** :
  1. Sélectionner l'exemple pré-configuré **Copernicus EOPF Zarr** (ou rechercher/charger son item STAC / URL Zarr).
  2. Vérifier que le portail inspecte la structure du store Zarr (groupes de résolutions ex. `r10m`, `r20m`, `r60m` et variables spectrales).
  3. Afficher une variable mono-bande avec une palette scientifique, puis une composition RGB à partir de 3 variables du produit EOPF.
  4. Naviguer à différents niveaux de zoom pour vérifier l'adaptation de la résolution / des overviews (ou niveaux multi-échelles).
  5. Interroger la valeur d'un pixel avec l'outil d'inspection.
- **Critères d'acceptation** :
  - Le store Zarr est lu directement depuis le stockage objet distant sans téléchargement complet.
  - La géolocalisation et la reprojection sur le fond OpenStreetMap sont exactes (alignement avec les routes/côtes OSM).
  - Les différents niveaux de résolution / pyramides GeoZarr ou groupes multi-résolutions sont détectés et exploités selon le zoom.
  - Les valeurs de variable retournées par l'inspecteur correspondent aux données du store Zarr.

---

## `SC-03` — Affichage d'un MNT en 3D

**Objectif** : Valider le rendu 3D interactif d'un Modèle Numérique de Terrain ARCO et le drapage de couches sur le relief.

- **Source de référence** : **Copernicus DEM GLO-30** (`cop-dem-glo-30` sur Element84 ou Planetary Computer) sur une zone montagneuse marquée (ex. Alpes / Mont-Blanc ou Pyrénées).
- **Étapes** :
  1. Charger l'exemple pré-configuré **MNT 3D** (ou rechercher un item `cop-dem-glo-30` sur une zone de relief).
  2. Activer le mode **3D** et incliner la caméra (`pitch > 45°`, rotation `bearing`).
  3. Activer le MNT comme source de terrain 3D et ajuster l'exagération verticale (`1.0x` → `2.5x`).
  4. Afficher le MNT en palette hypsométrique et/ou ombrage (hillshade).
  5. Superposer une image Sentinel-2 L2A (COG) ou le fond OpenStreetMap drapé sur le relief 3D.
  6. Cliquer sur un sommet et une vallée avec l'inspecteur.
- **Critères d'acceptation** :
  - Le relief 3D est clairement visible, continu et fluide lors des rotations/inclinaisons de caméra.
  - Le changement d'exagération verticale met immédiatement à jour l'amplitude du relief.
  - La couche satellite / fond cartographique se drape correctement sur la topographie 3D sans décalage géographique.
  - L'inspecteur affiche une altitude cohérente (en mètres) au point cliqué.

---

## `SC-04` — Affichage d'une mosaïque de plusieurs produits adjacents (Pyrénées · SWIR Neige)

**Objectif** : Valider la création et le rendu fluide d'une mosaïque virtuelle couvrant plusieurs tuiles satellites voisines au-dessus des **Pyrénées** en composition **fausses couleurs SWIR neige**.

- **Source de référence** : Mosaïque multi-tuiles Sentinel-2 L2A couvrant **l'intégralité de la chaîne des Pyrénées** (de l'Atlantique à la Méditerranée, `bbox: [-1.8, 42.3, 3.3, 43.25]`, `eo:cloud_cover <= 25 %`, déduplication MGRS pour sélectionner les meilleures scènes par tuile sur toute la chaîne) affichée par défaut en composition **Fausses couleurs Neige / Nuages (`Red / Green / SWIR1` — `B04/B03/B11`)**, avec possibilité de basculer vers **NDSI** ou d'autres compositions SWIR.
- **Étapes** :
  1. Lancer l'exemple pré-configuré **`SC-04 — Mosaïque Sentinel-2 (Pyrénées · SWIR Neige)`**, ou effectuer une recherche STAC paginée, cocher plusieurs items adjacents et cliquer sur **« Afficher mosaïque »**.
  2. Vérifier l'apparition d'une unique couche mosaïque en composition SWIR dans le gestionnaire de couches, et masquer si souhaité les emprises via le bouton **`Emprises`**.
  3. Naviguer sur la chaîne des Pyrénées de part et d'autre des jonctions entre tuiles sources, à faible zoom et à fort zoom.
  4. Basculer vers l'indice **NDSI** et modifier le critère de priorité de recouvrement (`cloud_asc` vs `date_desc`).
  5. Cliquer sur **`RAZ couches`** pour réinitialiser l'affichage.
- **Critères d'acceptation** :
  - Les produits adjacents s'affichent comme une couche continue sans trous noirs ni bandes `nodata` aux jonctions ; l'enneigement pyrénéen ressort distinctement en cyan/bleu (SWIR1).
  - Les réglages de contraste (`0..4500`) et de bandes s'appliquent uniformément à l'ensemble de la mosaïque, avec un chargement rapide en parallèle (`512×512` WebP).
  - Seuls les items intersectant la zone affichée sont lus par le backend lors du tuilage, en exploitant les overviews.

---

## `SC-05` — Affichage des bâtiments OSM / Overture Maps en GeoParquet (GeoArrow 3D)

**Objectif** : Valider l'onglet dédié **`OSM 3D`**, la résolution STAC Overture Maps, la lecture partielle GeoParquet 1.1 et le rendu vectoriel 3D via deck.gl / GeoArrow.

- **Source de référence** : **Bâtiments de la ville de Toulouse** issus d'**Overture Maps / OSM Buildings** (`stac.overturemaps.org`, partitions GeoParquet 1.1 sur Azure Blob, `bbox: [1.418, 43.588, 1.468, 43.620]`) ou URL GeoParquet directe.
- **Étapes** :
  1. Ouvrir l'onglet gauche **`OSM 3D`** et cliquer sur un raccourci ville (ex. **Toulouse** ou **Paris**) ou sur « Charger les bâtiments de la zone visible ».
  2. Vérifier le chargement des bâtiments extrudés en 3D selon l'attribut `height` (en mètres réels) et colorés par hauteur ou classe.
  3. Cliquer sur un bâtiment pour inspecter ses attributs (`height`, `num_floors`, `class`, `subtype`).
  4. Tester le garde-fou d'emprise à très faible zoom (message explicite invitant à zoomer).
- **Critères d'acceptation** :
  - La partition GeoParquet 1.1 est résolue automatiquement, filtrée par row-groups et par pré-filtrage vectorisé PyArrow `bbox`, puis transférée en binaire GeoArrow IPC.
  - Les bâtiments s'affichent en 3D sans gel de l'interface, avec inspection interactive au clic.

---

## `SC-06` — Fonds cartographiques, multi-catalogues et gestion des erreurs

**Objectif** : Valider les exigences transverses de robustesse et d'ergonomie.

- **Étapes** :
  1. Basculer successivement entre OpenStreetMap, Imagerie satellite, Topographique, Sombre et Aucun fond tout en conservant les couches satellites actives.
  2. Interroger successivement les 3 catalogues par défaut (Element84, Planetary Computer, CDSE).
  3. Charger une URL invalide ou un asset nécessitant des credentials absents, puis fournir des credentials valides (si testé sur ressource protégée).
- **Critères d'acceptation** :
  - Le changement de fond de carte préserve les couches actives, leur ordre et la position caméra 2D/3D.
  - Les 3 catalogues répondent via l'interface unifiée ; la signature SAS Planetary Computer fonctionne de façon transparente.
  - Les erreurs réseau/authentification affichent un message explicite dans l'interface sans planter l'application.

---

## `SC-07` — Bandeau de statistiques de latence et temps de chargement

**Objectif** : Valider la mesure et l'affichage en temps réel des latences STAC/ARCO, temps de chargement de vue, taux de cache et gestion des erreurs/annulations dans le bandeau inférieur (`06-statistiques-latence-et-chargement.md`).

- **Étapes** :
  1. Ouvrir le portail et vérifier la présence du bandeau compact en bas de l'écran (`<= 36 px`, compteurs initiaux à `—` / `0`).
  2. Exécuter une requête STAC puis charger une couche COG Sentinel-2 et une couche Zarr EOPF.
  3. Effectuer un déplacement/zoom rapide provoquant l'annulation de tuiles en vol, puis revenir sur une zone déjà visitée (cache).
  4. Déplier le tiroir détaillé pour inspecter la ventilation par couche/format, puis cliquer sur « Réinitialiser ».
  5. Provoquer une requête sur une URL invalide pour vérifier le compteur d'erreurs.
- **Critères d'acceptation** :
  - Le bandeau affiche la latence STAC, la latence moyenne et P95 des tuiles, le temps total de chargement de la vue, les requêtes en cours et le taux de `X-Cache: HIT` (qui augmente au retour sur la zone en cache).
  - Les requêtes annulées (`AbortError`) ne faussent pas la latence moyenne et ne sont pas comptées en erreur.
  - Le tiroir dépliable distingue les performances par couche/source et le bouton « Réinitialiser » remet les compteurs à zéro.
  - L'erreur réseau simulée incrémente le compteur d'erreurs et s'affiche dans le détail sans bloquer l'interface.

---

## Critères de validation CI / automatisation

- **Tests unitaires hors ligne (`test/unit/`)** : exécutables sans accès Internet à partir de petits fichiers synthétiques générés localement (COG avec overviews, store Zarr/GeoZarr multi-échelles, fichier GeoParquet, réponses STAC mockées).
- **Tests d'intégration en ligne (`test/integration/`)** : marqués optionnels (`pytest -m online`), exécutant les vérifications clés des scénarios `SC-01` à `SC-05` contre les catalogues publics réels.
