# Guide utilisateur

## 1. Exemples de référence en un clic

Dans le panneau gauche (**onglet Exemples**), 5 scénarios pré-configurés permettent de tester immédiatement le portail :
1. **SC-01 — Sentinel-2 L2A (COG)** : affichage d'une scène Sentinel-2 L2A sur OpenStreetMap, gestion des overviews, bascule vers fausses couleurs / NDVI et inspection de pixel.
2. **SC-02 — Copernicus EOPF (Zarr)** : introspection des groupes multi-résolutions (`r60m`/`r20m`/`r10m`) et affichage tuilé par chunks.
3. **SC-03 — MNT 3D (Alpes / Mont-Blanc)** : activation automatique du relief 3D, exagération verticale, ombrage (hillshade) et palette hypsométrique.
4. **SC-04 — Mosaïque Sentinel-2 adjacente** : assemblage virtuel de plusieurs tuiles contiguës avec choix de priorité de recouvrement.
5. **SC-05 — Vecteur GeoParquet (GeoArrow)** : chargement binaire Arrow IPC et rendu WebGL via deck.gl avec coloration par attribut et extrusion 3D.

## 2. Recherche STAC & Mosaïques

1. Choisissez un catalogue dans l'onglet **Recherche STAC** (Element84, Planetary Computer, CDSE, EOPF Samples ou un catalogue ajouté via **Paramètres**).
2. Sélectionnez une collection, une plage de dates, un seuil de couverture nuageuse (ou un filtre CQL2 JSON) et éventuellement dessinez une emprise via le bouton **Emprise**.
3. Survolez un résultat pour surligner son emprise sur la carte, cliquez sur **Afficher** ou dépliez **Assets** pour choisir un asset précis.
4. Cochez au moins 2 items adjacents puis cliquez sur **Créer mosaïque** pour générer une couche continue.

## 3. Relief 3D et fonds cartographiques

- Utilisez le sélecteur **Fond** dans la barre supérieure pour basculer entre **OpenStreetMap**, **Imagerie Satellite**, **Topographique**, **Sombre**, **Clair** ou **Aucun fond**.
- Activez **3D** (ou le bouton **Relief 3D** sur n'importe quelle couche MNT) et ajustez le curseur **Exagération verticale** (`0.5x` à `5.0x`) ainsi que l'**Ombrage topographique**.

## 4. Bandeau inférieur de latence et temps de chargement

En bas de l'écran, la barre compacte affiche en continu :
- les coordonnées du curseur et le zoom courant ;
- la latence **STAC** (dernière requête et moyenne glissante) ;
- la latence **Tuiles** (moyenne et P95 sur 100 tuiles) ;
- le temps total de chargement de la **Vue** (jusqu'à l'état `idle` de la carte) ;
- le taux de **Cache HIT**, la proportion **Direct JS**, le volume transféré, les requêtes en cours et les erreurs.

Cliquez sur **Détails** pour ouvrir le tiroir ventilé par couche/format (COG vs Zarr, niveau d'overview utilisé, temps backend vs client) ou sur **RAZ / Réinitialiser** pour remettre les compteurs à zéro.
