# 06 — Spécification : Statistiques de latence et temps de chargement

## 1. Contexte & Objectif

Lors de l'exploration de données satellites distantes (catalogues STAC externes, tuiles COG/Zarr générées à la volée, flux GeoParquet), l'utilisateur et l'ingénieur doivent pouvoir évaluer en temps réel la réactivité du portail, comparer les performances entre formats ARCO (ex. COG vs Zarr EOPF) et diagnostiquer les lenteurs (catalogue distant, lecture stockage objet, génération de tuile ou rendu client).

Cette spécification définit un **bandeau de télémétrie en bas de l'écran** affichant en continu les statistiques de latence et de temps de chargement, sans gêner la visualisation cartographique.

### Hors périmètre (Non-goals)
- Collecte et stockage centralisé de télémétrie multi-utilisateurs côté serveur (pas de stack Prometheus/Grafana obligatoire en v1).
- Profilage bas niveau WebGL/GPU image par image de type DevTools navigateur.
- Export historique long terme au-delà de la session courante du navigateur.

---

## 2. Métriques suivies (`EX-M-01` à `EX-M-05`)

| ID | Métrique | Définition mesurable | Unité / Format |
| :--- | :--- | :--- | :--- |
| `EX-M-01` | **Latence requêtes STAC** | Durée aller-retour client (`fetch`) de la dernière requête STAC (`/search`, `/collections`, `/items`) ainsi que la moyenne glissante sur les 20 dernières requêtes réussies. | `ms` (entier) |
| `EX-M-02` | **Latence tuiles ARCO (COG / Zarr / Mosaïque / MNT)** | Temps de chargement des tuiles raster sur une fenêtre glissante (les 100 dernières tuiles chargées) : **moyenne**, **P95** et **temps de traitement backend** (si en-tête `Server-Timing` présent). | `ms` (entier) |
| `EX-M-03` | **Temps de chargement complet d'une vue / couche** | Temps écoulé entre le début du chargement d'une couche (ou d'un déplacement de caméra) et le moment où toutes les tuiles/données visibles sont affichées (événement carte `idle` / fin du lot de requêtes). | `ms` ou `s` (`0.00 s` si `>= 1000 ms`) |
| `EX-M-04` | **Activité réseau et cache** | Nombre de requêtes actuellement en cours (`in-flight`), taux de succès du cache backend (`Hit %` via en-tête `X-Cache: HIT|MISS`) et compteur d'erreurs réseau sur la session. | Compteurs / `%` |
| `EX-M-05` | **Volume transféré (estimé)** | Somme des octets transférés pour les données ARCO/STAC de la fenêtre courante (via `Content-Length` ou `PerformanceResourceTiming.transferSize` lorsque disponible). | `Ko` / `Mo` |

---

## 3. User Stories

### `[US-PERF-01]` Afficher le bandeau permanent de latence en bas de l'écran
- **Récit :** En tant qu'utilisateur du portail, je veux voir un bandeau compact fixé en bas de l'écran affichant les statistiques clés de latence et de temps de chargement, afin de suivre les performances en temps réel sans masquer la carte ni les formulaires.
- **Critères d'acceptation :**
  - *Scénario nominal (état initial) :* Soit le portail ouvert sans aucune requête STAC ni couche ARCO chargée, Lorsque l'interface a fini de s'initialiser, Alors un bandeau horizontal d'une hauteur maximale de `36 px` est visible en bas de l'écran et affiche les indicateurs (`STAC`, `Tuiles moy / P95`, `Vue`, `Cache`, `En cours`) à l'état vide (`—` ou `0`).
  - *Scénario nominal (mise à jour temps réel) :* Soit une couche COG Sentinel-2 ajoutée sur la carte, Lorsque les tuiles sont chargées depuis le backend, Alors les compteurs `En cours` s'incrémentent puis reviennent à `0`, la latence moyenne et P95 des tuiles se mettent à jour en `ms` sous `< 500 ms` après réception, et le temps total de chargement de la vue s'affiche.
  - *Cas limite / Ergonomie :* Soit une résolution d'écran de `1280×720` avec les panneaux latéraux ouverts, Lorsque le bandeau inférieur est affiché, Alors il ne chevauche ni les boutons des formulaires latéraux ni la barre d'échelle/coordonnées (qui se positionnent proprement au-dessus ou sont intégrés dans la barre inférieure).
- **Impacts connus :** Layout frontend (zone pied de page), module de suivi des métriques frontend, client HTTP et écouteurs d'événements MapLibre / deck.gl.

### `[US-PERF-02]` Décomposer latence réseau, traitement backend et statut de cache
- **Récit :** En tant qu'ingénieur EO / développeur, je veux distinguer le temps total perçu côté navigateur, le temps de traitement côté backend et les hits/misses de cache, afin d'identifier si une lenteur provient du réseau, du stockage objet ou du cache.
- **Critères d'acceptation :**
  - *Scénario nominal :* Soit le backend renvoyant les en-têtes standards `Server-Timing` (ex. `app;dur=142`, `upstream;dur=98`) et `X-Cache: HIT` ou `MISS` (exposés via `Access-Control-Expose-Headers`), Lorsque des tuiles sont chargées une première fois puis rechargées à la même position, Alors le bandeau affiche le taux de cache (`Hit %`) en augmentation et la décomposition temps backend vs temps total est consultable dans le panneau détaillé.
  - *Cas limite / En-têtes absents :* Soit une source externe directe (ex. fond OpenStreetMap ou catalogue tiers sans en-tête `Server-Timing`/`X-Cache`), Lorsque des tuiles sont chargées, Alors le bandeau continue d'afficher la latence mesurée côté client sans erreur et indique `N/A` pour la partie backend/cache de cette source.
- **Impacts connus :** Middleware HTTP FastAPI (`Server-Timing`, `X-Cache`, `Access-Control-Expose-Headers`), intercepteur réseau frontend.

### `[US-PERF-03]` Consulter le détail par couche et réinitialiser les statistiques
- **Récit :** En tant qu'utilisateur comparant plusieurs sources (ex. Sentinel-2 COG vs Copernicus EOPF Zarr), je veux pouvoir déplier le bandeau inférieur pour voir les temps de chargement ventilés par couche/type de requête et remettre les compteurs à zéro, afin d'effectuer des mesures comparatives propres.
- **Critères d'acceptation :**
  - *Scénario nominal (panneau détaillé) :* Soit au moins deux couches actives (ex. une couche COG et une couche Zarr), Lorsque l'utilisateur clique sur le bouton d'expansion du bandeau inférieur, Alors un tiroir dépliable (hauteur max `220 px`) s'ouvre vers le haut et présente un tableau par couche/source : format (`STAC`, `COG`, `Zarr`, `GeoParquet`, `Mosaïque`, `MNT 3D`), nombre de requêtes, latence moyenne (`ms`), P95 (`ms`), taux de cache (`%`), niveau d'overview utilisé (si connu) et erreurs.
  - *Scénario nominal (réinitialisation) :* Soit des statistiques accumulées pendant la session, Lorsque l'utilisateur clique sur « Réinitialiser », Alors toutes les fenêtres glissantes, moyennes, P95, volumes et compteurs d'erreurs reviennent immédiatement à leur état initial (`—` / `0`).
  - *Scénario nominal (repli) :* Soit le tiroir détaillé ouvert, Lorsque l'utilisateur clique sur le bouton de repli, Alors seul le bandeau compact (`<= 36 px`) reste visible.
- **Impacts connus :** Composant UI bandeau/tiroir de statistiques, store d'état frontend.

### `[US-PERF-04]` Gérer proprement les requêtes annulées et les erreurs réseau
- **Récit :** En tant qu'utilisateur naviguant rapidement sur la carte, je veux que les requêtes annulées lors d'un zoom rapide ne faussent pas les latences affichées et que les vraies erreurs soient clairement comptabilisées, afin de disposer de métriques fiables.
- **Critères d'acceptation :**
  - *Cas limite (requêtes annulées) :* Soit un utilisateur effectuant un zoom rapide provoquant l'annulation (`AbortError`) de requêtes de tuiles obsolètes, Lorsque ces requêtes sont interrompues, Alors elles décrémentent le compteur `En cours` mais ne sont **ni** ajoutées au calcul de latence moyenne/P95 **ni** comptées comme erreurs réseau.
  - *Cas d'erreur (HTTP 4xx/5xx ou timeout) :* Soit un catalogue STAC ou une tuile renvoyant une erreur HTTP `502`/`504` ou un timeout, Lorsque l'échec survient, Alors le compteur d'erreurs dans le bandeau s'incrémente avec un indicateur visuel d'alerte, et le tiroir détaillé affiche la dernière erreur (source, code HTTP ou type d'erreur, horodatage).
- **Impacts connus :** Gestionnaire d'erreurs et d'annulation réseau frontend (`AbortController`).
