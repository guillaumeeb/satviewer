# Projet portail de visualisation de données satellites

## Intro

Le but de ce projet est de créer un visualisateur de données satellites hébergées en ligne sur du stockage objet et indexé dans des catalogues STAC. Le visualisateur est basé sur des tehcnologies Web et Python et peut afficher plusieurs couches de données ou cartographiques.

## Specifications

- Les technologies à utiliser sont Python et JavaScript
- Plusieurs fonds cartographiques doivent être proposés, notamment open street map.
- Des catalogues STAC comme celui d'AWS (Element84), Microsoft Planetary Computer et Copernicus data space doivent être branchés par défaut.
- L'éditeur peut afficher les données ARCO : CoG, GeoZarr, Zarr, GeoParquet
- Les données à afficher sont sélectionner directement dans une liste d'item stack, ou choisies via une requête STAC.
- L'affichage des données ARCO gère les niveaux d'overview.
- Affichage 3D
- En plus des formulaires et zones d'affichage, des statistiques de latence et de temps de chargements doivent être affichées en bas de l'écran.
- La couche cartographique javascript doit lire les données en direct sans passer par un tile serveur à chaque fois que c'est possible.

## Structure

- src: source de code
- test: tests unitaires et fonctionnels
- doc: documentation du projet écrite en Markdown et générée.
- specs: la spécification du projet
- design: modélisation et conception du projet

## Stack techno

- Python
- JavaScript
- Application web
- Réutilisation des librairies (lonboard, deck.gl, maplibre)
-

## Tests et exemples

- Affichage COG type Sentinel 2 L2A.
- Affichage Zarr des sample copernicus EOPF.
- Affichage d'un MNT en 3D
- Affichage d'une mosaique de plusieurs produits adjacents.