"""Routes HTTP pour la gestion sécurisée des credentials optionnels de session."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel

from satviewer.api.dependencies import AppServices, get_services
from satviewer.security.credentials import ProviderAuthStatus, SessionCredentials

router = APIRouter(prefix="/api/v1/session", tags=["Session Credentials"])


class SessionTokenResponse(BaseModel):
    """Réponse après stockage de credentials de session (aucun secret renvoyé)."""

    session_token: str
    status: ProviderAuthStatus


@router.post("/credentials", response_model=SessionTokenResponse)
async def store_session_credentials(
    payload: SessionCredentials,
    x_session_token: str | None = Header(default=None, alias="X-Session-Token"),
    services: AppServices = Depends(get_services),
) -> SessionTokenResponse:
    """Enregistre des credentials optionnels en mémoire serveur avec TTL et renvoie un token opaque."""
    token = services.vault.store(payload, existing_token=x_session_token)
    return SessionTokenResponse(
        session_token=token,
        status=services.vault.status(token),
    )


@router.get("/status", response_model=ProviderAuthStatus)
async def get_session_status(
    x_session_token: str | None = Header(default=None, alias="X-Session-Token"),
    services: AppServices = Depends(get_services),
) -> ProviderAuthStatus:
    """Indique quels fournisseurs disposent de credentials actifs sans exposer de secret."""
    return services.vault.status(x_session_token)


@router.delete("/credentials", response_model=ProviderAuthStatus)
async def delete_session_credentials(
    x_session_token: str | None = Header(default=None, alias="X-Session-Token"),
    services: AppServices = Depends(get_services),
) -> ProviderAuthStatus:
    """Purge immédiatement les credentials associés au token de session."""
    services.vault.revoke(x_session_token)
    return services.vault.status(None)
