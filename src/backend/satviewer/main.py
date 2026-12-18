"""Point d'entrée FastAPI de SatViewer (API REST + service du portail web)."""

from __future__ import annotations

import ctypes
import sys
from typing import Any

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from satviewer import __version__
from satviewer.api import catalogs, mosaics, presets, session, tiles, vectors
from satviewer.api.dependencies import build_services
from satviewer.api.errors import register_exception_handlers
from satviewer.config import (
    Settings,
    configure_gdal_env,
    configure_ssl_truststore,
    get_settings,
)
from satviewer.infra.telemetry import TelemetryMiddleware, configure_logging


def create_app(settings: Settings | None = None) -> FastAPI:
    """Construit et configure l'application FastAPI SatViewer."""
    cfg = settings or get_settings()
    configure_logging(cfg.log_level)
    configure_gdal_env()
    configure_ssl_truststore()

    app = FastAPI(
        title=cfg.app_name,
        version=__version__,
        description=(
            "Portail de visualisation 2D/3D de données satellites ARCO "
            "(COG, Zarr/GeoZarr, GeoParquet) et catalogues STAC."
        ),
    )

    app.state.services = build_services(cfg)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Server-Timing", "X-Cache", "X-Overview-Level", "Content-Length"],
    )
    app.add_middleware(TelemetryMiddleware)
    register_exception_handlers(app)

    @app.get("/health", tags=["System"])
    async def health() -> dict[str, Any]:
        services = app.state.services
        return {
            "status": "ok",
            "version": __version__,
            "tile_cache": services.tile_cache.stats(),
            "metadata_cache": services.meta_cache.stats(),
        }

    app.include_router(presets.router)
    app.include_router(catalogs.router)
    app.include_router(tiles.router)
    app.include_router(vectors.router)
    app.include_router(mosaics.router)
    app.include_router(session.router)

    frontend_dir = cfg.frontend_dir
    if frontend_dir.exists() and (frontend_dir / "index.html").exists():
        app.mount("/static", StaticFiles(directory=str(frontend_dir)), name="frontend-static")

        @app.get("/", include_in_schema=False)
        async def serve_index() -> FileResponse:
            return FileResponse(frontend_dir / "index.html")

    return app


app = create_app()


def _disable_windows_quick_edit() -> None:
    """Désactive le mode QuickEdit de la console Windows pour éviter qu'un clic terminal ne gèle Uvicorn."""
    if sys.platform != "win32":
        return
    try:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.GetStdHandle(-10)  # STD_INPUT_HANDLE
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            enable_quick_edit = 0x0040
            enable_extended_flags = 0x0080
            new_mode = (mode.value & ~enable_quick_edit) | enable_extended_flags
            kernel32.SetConsoleMode(handle, new_mode)
    except Exception:
        return


def run() -> None:
    """Lance le serveur Uvicorn en ligne de commande (`satviewer`)."""
    _disable_windows_quick_edit()
    cfg = get_settings()
    uvicorn.run(
        "satviewer.main:app",
        host=cfg.host,
        port=cfg.port,
        reload=False,
    )


if __name__ == "__main__":
    run()
