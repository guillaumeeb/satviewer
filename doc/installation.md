# Installation et démarrage

## 1. Démarrage local (Python >= 3.10, sans Node.js requis)

Le portail web JavaScript repose sur des modules ES natifs servis directement par FastAPI.

```bash
python -m venv .venv
# Windows PowerShell :
.\.venv\Scripts\Activate.ps1
# Linux / macOS :
# source .venv/bin/activate

pip install -e ".[dev]"
satviewer
```

Ouvrir ensuite `http://127.0.0.1:8000` dans un navigateur moderne (WebGL 2).
La documentation interactive OpenAPI/Swagger est disponible sur `http://127.0.0.1:8000/docs`.

## 2. Démarrage via Docker

### Développement / test local (`http://localhost:8000`)
```bash
docker compose up --build
```

### Production sur VM Linux / Scaleway (HTTPS automatique via Caddy)
1. Copier `.env.example` vers `.env` et renseigner `SATVIEWER_DOMAIN` :
   - **Avec un domaine propre** : `SATVIEWER_DOMAIN=satviewer.mon-domaine.fr` (enregistrement DNS `A` pointant vers l'IP publique de la VM).
   - **Sans domaine propre (avec l'IP publique Scaleway ex. `51.159.12.34`)** : utiliser `SATVIEWER_DOMAIN=51-159-12-34.sslip.io` — Caddy obtiendra automatiquement un vrai certificat HTTPS Let's Encrypt reconnu par tous les navigateurs.
   - *(Ne pas laisser `:80`, qui désactive HTTPS, et ne pas préfixer par `https://`.)*
2. Ouvrir les ports **`80/TCP`** (indispensable au challenge HTTP-01 Let's Encrypt + redirection) et **`443/TCP`** dans le Security Group Scaleway et le pare-feu local (`ufw`).
3. Lancer la stack complète :
```bash
cp .env.example .env
docker compose -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.prod.yml logs -f caddy
```

## 3. Exécution des tests et vérifications qualité

```bash
# Tests hors ligne (unitaires, intégration, validation SC-01..SC-07)
pytest -m "not online"

# Tests d'intégration en ligne optionnels contre les catalogues publics
pytest -m online

# Lint & typage statique
ruff check src/backend test
mypy src/backend
```

## 4. Variables d'environnement optionnelles (`.env`)

| Variable | Défaut | Rôle |
| :--- | :--- | :--- |
| `SATVIEWER_HOST` | `127.0.0.1` | Adresse d'écoute |
| `SATVIEWER_PORT` | `8000` | Port HTTP |
| `SATVIEWER_PC_SUBSCRIPTION_KEY` | *(vide)* | Clé d'abonnement Planetary Computer (optionnelle) |
| `SATVIEWER_CDSE_ACCESS_TOKEN` | *(vide)* | Token Bearer OAuth2 Copernicus CDSE (optionnel) |
| `SATVIEWER_AWS_ACCESS_KEY_ID` / `SECRET_ACCESS_KEY` | *(vide)* | Clés S3 optionnelles pour assets privés |
| `SATVIEWER_ALLOW_PRIVATE_URLS` | `false` | Autoriser les IPs privées (développement local uniquement) |
