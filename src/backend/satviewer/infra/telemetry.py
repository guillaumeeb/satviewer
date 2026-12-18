"""Middleware HTTP de télémétrie (Server-Timing, X-Cache, X-Overview-Level) et journalisation."""

from __future__ import annotations

import contextvars
import json
import logging
import time
from dataclasses import dataclass
from typing import Any

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response


@dataclass
class RequestTelemetryContext:
    """Métriques accumulées au fil du traitement d'une requête HTTP."""

    upstream_ms: float = 0.0
    render_ms: float = 0.0
    cache_status: str = "BYPASS"
    overview_level: str | None = None


_telemetry_var: contextvars.ContextVar[RequestTelemetryContext | None] = contextvars.ContextVar(
    "satviewer_request_telemetry",
    default=None,
)


def get_request_telemetry() -> RequestTelemetryContext | None:
    """Retourne le contexte de télémétrie de la requête courante s'il existe."""
    return _telemetry_var.get()


def record_upstream_duration(duration_ms: float) -> None:
    """Ajoute une durée d'appel distant (STAC ou stockage objet) au contexte courant."""
    ctx = _telemetry_var.get()
    if ctx is not None:
        ctx.upstream_ms += max(0.0, duration_ms)


def record_render_duration(duration_ms: float) -> None:
    """Ajoute une durée de rendu/encodage au contexte courant."""
    ctx = _telemetry_var.get()
    if ctx is not None:
        ctx.render_ms += max(0.0, duration_ms)


def set_cache_status(status: str) -> None:
    """Définit le statut de cache de la réponse courante (HIT, MISS ou BYPASS)."""
    ctx = _telemetry_var.get()
    if ctx is not None:
        ctx.cache_status = status


def set_overview_level(level: str | int | None) -> None:
    """Définit le niveau d'overview/pyramide utilisé pour la tuile courante."""
    ctx = _telemetry_var.get()
    if ctx is not None and level is not None:
        ctx.overview_level = str(level)


def format_server_timing(total_ms: float, ctx: RequestTelemetryContext) -> str:
    """Formate la valeur de l'en-tête HTTP standard Server-Timing."""
    parts = [f"app;dur={total_ms:.1f}"]
    if ctx.upstream_ms > 0:
        parts.append(f"upstream;dur={ctx.upstream_ms:.1f}")
    if ctx.render_ms > 0:
        parts.append(f"render;dur={ctx.render_ms:.1f}")
    return ", ".join(parts)


class StructuredLogger:
    """Émet des journaux JSON structurés sans exposer de secrets."""

    def __init__(self, name: str = "satviewer") -> None:
        self._logger = logging.getLogger(name)

    def info(self, event: str, **fields: Any) -> None:
        self._logger.info(json.dumps({"event": event, **fields}, default=str))

    def warning(self, event: str, **fields: Any) -> None:
        self._logger.warning(json.dumps({"event": event, **fields}, default=str))

    def error(self, event: str, **fields: Any) -> None:
        self._logger.error(json.dumps({"event": event, **fields}, default=str))


def configure_logging(level: str = "INFO") -> None:
    """Configure la journalisation standard du backend."""
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )


class TelemetryMiddleware(BaseHTTPMiddleware):
    """Mesure chaque requête API et expose Server-Timing, X-Cache et X-Overview-Level."""

    def __init__(self, app: Any) -> None:
        super().__init__(app)
        self._log = StructuredLogger("satviewer.http")

    async def dispatch(self, request: Request, call_next: Any) -> Response:
        ctx = RequestTelemetryContext()
        token = _telemetry_var.set(ctx)
        start = time.perf_counter()
        try:
            response: Response = await call_next(request)
        finally:
            total_ms = (time.perf_counter() - start) * 1000.0
            _telemetry_var.reset(token)

        response.headers["Server-Timing"] = format_server_timing(total_ms, ctx)
        response.headers["X-Cache"] = ctx.cache_status
        if ctx.overview_level is not None:
            response.headers["X-Overview-Level"] = ctx.overview_level
        response.headers["Access-Control-Expose-Headers"] = (
            "Server-Timing, X-Cache, X-Overview-Level, Content-Length, "
            "X-Feature-Count, X-Overture-Release, X-Parquet-Source"
        )

        if request.url.path == "/" or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache, must-revalidate"

        if request.url.path.startswith("/api/"):
            self._log.info(
                "http_request",
                method=request.method,
                path=request.url.path,
                status=response.status_code,
                duration_ms=round(total_ms, 2),
                upstream_ms=round(ctx.upstream_ms, 2),
                cache=ctx.cache_status,
                overview=ctx.overview_level,
            )
        return response
