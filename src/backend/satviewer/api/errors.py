"""Gestionnaires d'exceptions FastAPI garantissant un format d'erreur JSON homogène."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from satviewer.arco.cog import ArcoReadError
from satviewer.arco.rendering import ExpressionError
from satviewer.catalogs.connectors import CatalogError
from satviewer.security.ssrf import UnsafeUrlError


def _error_response(code: str, message: str, status_code: int, details: dict | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "code": code,
                "message": message,
                "details": details or {},
            }
        },
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Enregistre les traducteurs d'exceptions métiers vers réponses HTTP JSON."""

    @app.exception_handler(UnsafeUrlError)
    async def handle_unsafe_url(_request: Request, exc: UnsafeUrlError) -> JSONResponse:
        return _error_response("UNSAFE_URL", str(exc), 400)

    @app.exception_handler(ExpressionError)
    async def handle_expression_error(_request: Request, exc: ExpressionError) -> JSONResponse:
        return _error_response("INVALID_EXPRESSION", str(exc), 400)

    @app.exception_handler(CatalogError)
    async def handle_catalog_error(_request: Request, exc: CatalogError) -> JSONResponse:
        return _error_response(exc.code, str(exc), exc.status_code)

    @app.exception_handler(ArcoReadError)
    async def handle_arco_error(_request: Request, exc: ArcoReadError) -> JSONResponse:
        return _error_response(exc.code, str(exc), exc.status_code)

    @app.exception_handler(ValueError)
    async def handle_value_error(_request: Request, exc: ValueError) -> JSONResponse:
        return _error_response("INVALID_PARAMETER", str(exc), 400)
