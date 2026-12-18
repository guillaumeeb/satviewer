"""Protection SSRF sur les URLs distantes et validation des chemins locaux autorisés."""

from __future__ import annotations

import ipaddress
import socket
from pathlib import Path
from typing import Protocol
from urllib.parse import urlparse


class UnsafeUrlError(ValueError):
    """Exception levée lorsqu'une URL est interdite par la politique de sécurité SSRF."""


class UrlSecurityGuard(Protocol):
    """Contrat de validation des URLs externes ou locales."""

    def validate_remote_url(self, url: str) -> str:
        """Valide une URL avant lecture réseau ou locale et lève UnsafeUrlError si interdite."""
        ...


def _is_forbidden_ip(ip_text: str) -> bool:
    """Vérifie si une adresse IP appartient à une plage privée, loopback ou link-local."""
    addr = ipaddress.ip_address(ip_text)
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


class DefaultUrlSecurityGuard:
    """Garde SSRF validant schémas, hôtes, résolution DNS et racines locales whitelists."""

    def __init__(
        self,
        *,
        allow_http: bool = True,
        allow_private_urls: bool = False,
        allowed_local_roots: list[str] | None = None,
        resolve_dns: bool = True,
    ) -> None:
        self._allow_http = allow_http
        self._allow_private_urls = allow_private_urls
        self._allowed_local_roots = [
            Path(root).resolve() for root in (allowed_local_roots or []) if root
        ]
        self._resolve_dns = resolve_dns

    def validate_remote_url(self, url: str) -> str:
        cleaned = url.strip()
        if not cleaned:
            raise UnsafeUrlError("L'URL ne peut pas être vide.")

        parsed = urlparse(cleaned)
        scheme = parsed.scheme.lower()

        # Chemin local (POSIX, file:// ou lecteur Windows ex. C:\...)
        is_windows_drive = len(scheme) == 1 and len(cleaned) >= 2 and cleaned[1] == ":"
        if scheme in ("", "file") or is_windows_drive:
            return self._validate_local_path(cleaned, scheme if not is_windows_drive else "")

        allowed_schemes = {"https", "s3"}
        if self._allow_http:
            allowed_schemes.add("http")

        if scheme not in allowed_schemes:
            raise UnsafeUrlError(f"Schéma d'URL non autorisé : '{scheme}'.")

        hostname = parsed.hostname
        if not hostname:
            raise UnsafeUrlError("L'URL doit contenir un nom d'hôte valide.")

        if scheme == "s3":
            # Pour s3://bucket/key, hostname correspond au nom du bucket.
            return cleaned

        if self._allow_private_urls:
            return cleaned

        lowered_host = hostname.lower()
        if lowered_host in {"localhost", "localhost.localdomain"} or lowered_host.endswith(".local"):
            raise UnsafeUrlError(f"Hôte interne interdit : '{hostname}'.")

        try:
            ip_obj = ipaddress.ip_address(hostname)
        except ValueError:
            ip_obj = None

        if ip_obj is not None:
            if _is_forbidden_ip(str(ip_obj)):
                raise UnsafeUrlError(f"Adresse IP privée ou réservée interdite : '{hostname}'.")
            return cleaned

        if self._resolve_dns:
            try:
                infos = socket.getaddrinfo(hostname, parsed.port or 443, type=socket.SOCK_STREAM)
            except socket.gaierror:
                # Laisse le client HTTP renvoyer une erreur réseau explicite si l'hôte est injoignable.
                return cleaned
            for info in infos:
                ip_str = str(info[4][0])
                if _is_forbidden_ip(ip_str):
                    raise UnsafeUrlError(
                        f"L'hôte '{hostname}' résout vers une adresse interne interdite."
                    )

        return cleaned

    def _validate_local_path(self, raw_url: str, scheme: str) -> str:
        if not self._allowed_local_roots:
            raise UnsafeUrlError(
                "L'accès aux fichiers locaux est désactivé par la politique de sécurité."
            )
        if scheme == "file":
            parsed = urlparse(raw_url)
            path_str = parsed.path
            # Sous Windows, urlparse('file:///C:/foo') produit '/C:/foo'.
            if len(path_str) >= 3 and path_str[0] == "/" and path_str[2] == ":":
                path_str = path_str[1:]
            candidate = Path(path_str).resolve()
        else:
            candidate = Path(raw_url).resolve()

        for root in self._allowed_local_roots:
            try:
                candidate.relative_to(root)
                return str(candidate)
            except ValueError:
                continue

        raise UnsafeUrlError("Chemin local hors des répertoires autorisés.")
