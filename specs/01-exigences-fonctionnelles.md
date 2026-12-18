# 01 — Exigences fonctionnelles

## 1. Utilisateurs cibles et cas d'usage principaux

Le portail s'adresse aux ingénieurs observation de la Terre, géomaticiens, data scientists géospatiaux et développeurs souhaitant explorer et vérifier rapidement des données satellites cloud-natives sans les télécharger localement.

### Cas d'usage clés
1. **Explorer un catalogue STAC** : choisir un catalogue (Element84, Planetary Computer, CDSE ou catalogue personnalisé), filtrer par zone géographique, période, collection et métadonnées, puis prévisualiser les emprises sur la carte.
2. **Sélectionner directement un item ou une ressource** : charger un item STAC depuis une liste pré-configurée (exemples de référence) ou par URL directe d'item STAC / asset ARCO.
3. **Visualiser et styler des couches ARCO** : afficher des images COG, des cubes/pyramides Zarr/GeoZarr et des tables GeoParquet, ajuster bandes, palettes, seuils, opacité et ordre d'empilement.
4. **Assembler une mosaïque** : combiner plusieurs items STAC adjacents en une couche continue pour couvrir une zone dépassant une seule tuile satellite.
5. **Explorer en 3D** : activer un Modèle Numérique de Terrain (MNT) pour visualiser le relief en 3D et draper des données satellites ou fonds de carte sur la topographie.
6. **Inspecter les données** : interroger les valeurs de pixels (bandes/variables) ou les attributs vectoriels en un point donné.

---

## 2. Fonds cartographiques (`EX-F-01` à `EX-F-04`)

| ID | Exigence | Priorité |
| :--- | :--- | :--- |
| `EX-F-01` | Le portail doit proposer plusieurs fonds cartographiques sélectionnables à tout moment par l'utilisateur. | Obligatoire |
| `EX-F-02` | **OpenStreetMap** (tuiles standard ou style vectoriel OSM) doit être disponible par défaut dès l'ouverture du portail. | Obligatoire |
| `EX-F-03` | Au moins trois autres fonds complémentaires doivent être proposés par défaut : un fond **imagerie satellite** (ex. Esri World Imagery / Sentinel-2 cloudless), un fond **topographique / relief** (ex. OpenTopoMap) et un fond **neutre/sombre** (ex. Carto Positron / Dark Matter) adapté à la lecture de données thématiques. | Obligatoire |
| `EX-F-04` | L'utilisateur doit pouvoir masquer complètement le fond de carte (mode « aucun fond ») ou ajouter un fond personnalisé (URL XYZ / TMS / style MapLibre JSON). | Souhaitable |

---

## 3. Découverte et sélection de données STAC (`EX-F-05` à `EX-F-12`)

| ID | Exigence | Priorité |
| :--- | :--- | :--- |
| `EX-F-05` | Le portail doit proposer deux modes complémentaires de sélection de données : **(a) sélection directe dans une liste d'items STAC** (liste d'exemples pré-chargés, favoris ou résultats d'une collection) et **(b) requête STAC dynamique**. | Obligatoire |
| `EX-F-06` | Le mode **requête STAC** doit permettre de filtrer sur : le catalogue cible, une ou plusieurs collections (avec pré-sélection automatique d'une collection ARCO publique), une emprise spatiale (emprise courante de la carte ou BBOX dessinée), une plage temporelle (date début / date fin) et un nombre maximal de résultats, avec **pagination bidirectionnelle** (`Précédent` / `Page N` / `Suivant` supportant `body.next`, `body.token` et `page`). | Obligatoire |
| `EX-F-07` | Le mode requête STAC doit permettre des filtres sur les propriétés STAC courantes (ex. couverture nuageuse `eo:cloud_cover <= X%`) et, pour les catalogues compatibles, des filtres avancés CQL2 / JSON. | Obligatoire |
| `EX-F-08` | Les résultats d'une recherche STAC doivent être affichés simultanément sous forme de **liste paginée** (ID, date d'acquisition, collection, couverture nuageuse, aperçu/thumbnail, badges de formats ARCO ou avertissement `Non-ARCO`) et d'**emprises géographiques (footprints)** interactives sur la carte, avec un bouton bascule permanent **`Emprises`** permettant de masquer ou réafficher ces emprises à tout moment. | Obligatoire |
| `EX-F-09` | Le survol ou la sélection d'un item dans la liste doit mettre en surbrillance son emprise sur la carte, et inversement le clic sur une emprise doit sélectionner l'item correspondant. | Obligatoire |
| `EX-F-10` | L'utilisateur doit pouvoir inspecter la liste des **assets** d'un item STAC (avec leur type MIME/format : COG, Zarr/GeoZarr, GeoParquet, métadonnées) et choisir quels assets ou combinaisons de bandes ajouter comme couche sur la carte. | Obligatoire |
| `EX-F-11` | L'utilisateur doit pouvoir charger directement une URL d'item STAC, de catalogue STAC ou de ressource ARCO (COG, Zarr, GeoParquet) non présente dans les catalogues pré-configurés. | Obligatoire |
| `EX-F-12` | Le portail doit proposer un menu d'**exemples pré-configurés** permettant de charger en un clic les cas de démonstration de référence (Sentinel-2 L2A COG, Zarr v3 EOPF, MNT 3D Alpes, Mosaïque Sentinel-2 Pyrénées en composition SWIR neige, GeoParquet). | Obligatoire |
| `EX-F-12b` | Un onglet dédié **`OSM 3D`** dans le panneau gauche doit permettre de charger directement les **bâtiments OSM / Overture Maps (GeoParquet 1.1)** sur la zone visible de la carte ou via des raccourcis villes, avec filtrage par hauteur minimale, coloration par attribut (`height`, `class`, `subtype`) et extrusion 3D automatique en mètres réels. | Obligatoire |

---

## 4. Gestion des couches (`EX-F-13` à `EX-F-20`)

| ID | Exigence | Priorité |
| :--- | :--- | :--- |
| `EX-F-13` | Le portail doit permettre d'afficher **simultanément plusieurs couches** hétérogènes (fonds de carte, COG, Zarr/GeoZarr, GeoParquet, mosaïques, emprises STAC). | Obligatoire |
| `EX-F-14` | Pour chaque couche active, l'utilisateur doit pouvoir : afficher/masquer la couche, ajuster son opacité (`0 %` à `100 %`), zoomer sur son emprise géographique, consulter ses métadonnées et la supprimer ; un bouton global **`RAZ couches`** doit permettre de réinitialiser/supprimer en un clic l'ensemble des couches affichées. | Obligatoire |
| `EX-F-15` | L'utilisateur doit pouvoir réordonner l'empilement (z-order) des couches par glisser-déposer ou boutons monter/descendre. | Obligatoire |
| `EX-F-16` | Pour les couches raster (COG, Zarr/GeoZarr, mosaïques), l'utilisateur doit pouvoir configurer le rendu : choix des bandes (monobande ou composition RGB), préréglages spectraux incluant **Vraies couleurs**, **Fausses couleurs NIR**, **NDVI**, **NDWI**, **NDSI** `(Green - SWIR1) / (Green + SWIR1)` et **compositions fausses couleurs SWIR pour la neige** (`Red/Green/SWIR1`, `SWIR1/NIR/Red`, `SWIR2/NIR/Red`), palette de couleurs (*colormap*), bornes min/max et rééchantillonnage, avec résolution automatique des alias de bandes entre catalogues (`swir16`↔`B11`, `swir22`↔`B12`, etc.). | Obligatoire |
| `EX-F-17` | Pour les couches multidimensionnelles (Zarr/GeoZarr), l'utilisateur doit pouvoir sélectionner le groupe, la variable et la tranche sur les dimensions additionnelles (ex. date/temps, bande, niveau d'altitude) lorsqu'elles existent. | Obligatoire |
| `EX-F-18` | Pour les couches vectorielles (GeoParquet), l'utilisateur doit pouvoir configurer la couleur de remplissage/contour (fixe ou pilotée par un attribut numérique/catégoriel), la taille des points / épaisseur des lignes et un filtrage simple par attribut. | Obligatoire |
| `EX-F-19` | Une **légende dynamique** doit refléter les palettes, bornes et classes des couches visibles. | Souhaitable |
| `EX-F-20` | Un outil d'**inspection au clic** doit permettre d'afficher les coordonnées géographiques (`lon`, `lat`), l'altitude (si un MNT est actif), les valeurs de bandes/variables des couches rasters visibles et les propriétés attributaires des entités GeoParquet cliquées. | Obligatoire |

---

## 5. Mosaïques multi-produits (`EX-F-21` à `EX-F-24`)

| ID | Exigence | Priorité |
| :--- | :--- | :--- |
| `EX-F-21` | L'utilisateur doit pouvoir sélectionner plusieurs items STAC (y compris sur plusieurs pages de résultats, avec boutons « Tout cocher / Décocher ») et créer/afficher en une action une **couche mosaïque virtuelle** regroupant les items sélectionnés, en choisissant la règle de priorité de recouvrement dès la création. | Obligatoire |
| `EX-F-22` | La couche mosaïque doit se comporter comme une couche raster unique dans le gestionnaire de couches (opacité, visibilité, choix de bandes/colormap, zoom sur emprise globale). | Obligatoire |
| `EX-F-23` | L'utilisateur doit pouvoir choisir la règle de priorité dans les zones de recouvrement entre produits adjacents (ex. produit le plus récent, plus faible couverture nuageuse, ordre de sélection). | Obligatoire |
| `EX-F-24` | La mosaïque doit supporter un affichage homogène sur toute son étendue (mêmes bornes de contraste / étirement appliqués à tous les items constituant la mosaïque). | Obligatoire |

---

## 6. Persistance de vue et partage (`EX-F-25` à `EX-F-26`)

| ID | Exigence | Priorité |
| :--- | :--- | :--- |
| `EX-F-25` | L'état courant de la vue (position caméra 2D/3D, fond de carte, couches actives et leurs paramètres de rendu) doit pouvoir être exporté et réimporté au format JSON. | Souhaitable |
| `EX-F-26` | Le portail doit conserver la configuration des catalogues ajoutés localement dans le navigateur (`localStorage`) sans stocker de secrets en clair de manière non maîtrisée. | Souhaitable |
