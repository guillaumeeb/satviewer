"""Coffre mémoire éphémère de credentials optionnels par session (jamais exposés ni journalisés)."""

from __future__ import annotations

import secrets

from pydantic import BaseModel, Field

from satviewer.config import Settings
from satviewer.infra.cache import CacheStore


class SessionCredentials(BaseModel):
    """Credentials optionnels fournis par l'utilisateur pour sa session."""

    pc_subscription_key: str | None = Field(default=None, repr=False)
    cdse_access_token: str | None = Field(default=None, repr=False)
    aws_access_key_id: str | None = Field(default=None, repr=False)
    aws_secret_access_key: str | None = Field(default=None, repr=False)
    aws_s3_endpoint: str | None = None


class ProviderAuthStatus(BaseModel):
    """Statut non sensible des credentials configurés (serveur ou session)."""

    planetary_computer: bool = False
    cdse: bool = False
    s3: bool = False
    has_session: bool = False


class SessionCredentialVault:
    """Stocke les credentials optionnels de session en mémoire avec TTL via CacheStore."""

    def __init__(self, cache: CacheStore, settings: Settings) -> None:
        self._cache = cache
        self._settings = settings

    def store(self, credentials: SessionCredentials, existing_token: str | None = None) -> str:
        """Enregistre ou met à jour des credentials et retourne un identifiant opaque de session."""
        token = existing_token or secrets.token_urlsafe(32)
        self._cache.set(self._key(token), credentials, ttl_seconds=self._settings.session_ttl_seconds)
        return token

    def get(self, session_token: str | None) -> SessionCredentials:
        """Fusionne les credentials serveur (.env) et les surcharges éventuelles de la session."""
        session_creds: SessionCredentials | None = None
        if session_token:
            stored = self._cache.get(self._key(session_token))
            if isinstance(stored, SessionCredentials):
                session_creds = stored

        return SessionCredentials(
            pc_subscription_key=(
                (session_creds.pc_subscription_key if session_creds else None)
                or self._settings.pc_subscription_key
            ),
            cdse_access_token=(
                (session_creds.cdse_access_token if session_creds else None)
                or self._settings.cdse_access_token
            ),
            aws_access_key_id=(
                (session_creds.aws_access_key_id if session_creds else None)
                or self._settings.aws_access_key_id
            ),
            aws_secret_access_key=(
                (session_creds.aws_secret_access_key if session_creds else None)
                or self._settings.aws_secret_access_key
            ),
            aws_s3_endpoint=(
                (session_creds.aws_s3_endpoint if session_creds else None)
                or self._settings.aws_s3_endpoint
            ),
        )

    def revoke(self, session_token: str | None) -> None:
        """Supprime immédiatement les credentials d'une session."""
        if session_token:
            self._cache.delete(self._key(session_token))

    def status(self, session_token: str | None) -> ProviderAuthStatus:
        """Retourne l'état d'activation des credentials sans jamais exposer de secret."""
        merged = self.get(session_token)
        has_session = bool(session_token and self._cache.get(self._key(session_token)) is not None)
        return ProviderAuthStatus(
            planetary_computer=bool(merged.pc_subscription_key),
            cdse=bool(merged.cdse_access_token),
            s3=bool(merged.aws_access_key_id and merged.aws_secret_access_key),
            has_session=has_session,
        )

    @staticmethod
    def _key(token: str) -> str:
        return f"session_creds:{token}"
