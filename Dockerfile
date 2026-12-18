FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SATVIEWER_HOST=0.0.0.0 \
    SATVIEWER_PORT=8000 \
    SATVIEWER_FRONTEND_DIR=/app/src/frontend

# Bibliothèques système requises par les wheels manylinux de rasterio/GDAL et numcodecs
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        ca-certificates \
        libexpat1 \
        libgomp1 && \
    rm -rf /var/lib/apt/lists/*

COPY pyproject.toml AGENTS.md ./
COPY src ./src

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir .

EXPOSE 8000

CMD ["satviewer"]
