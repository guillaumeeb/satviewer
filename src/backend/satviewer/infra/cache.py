"""Interface CacheStore et implémentation mémoire LRU thread-safe avec TTL."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Protocol


class CacheStore(Protocol):
    """Contrat d'accès au cache applicatif (remplaçable par Redis/disque sans changer le métier)."""

    def get(self, key: str) -> Any | None:
        """Retourne la valeur associée à la clé si elle existe et n'est pas expirée."""
        ...

    def set(self, key: str, value: Any, ttl_seconds: int) -> None:
        """Stocke une valeur pour une durée de vie donnée en secondes."""
        ...

    def delete(self, key: str) -> None:
        """Supprime une entrée du cache si présente."""
        ...

    def clear(self) -> None:
        """Vide intégralement le cache."""
        ...

    def stats(self) -> dict[str, int]:
        """Retourne les statistiques opérationnelles du cache (size, hits, misses)."""
        ...


@dataclass(slots=True)
class _CacheEntry:
    value: Any
    expires_at: float


class LRUCacheStore:
    """Cache mémoire LRU borné avec expiration TTL et accès thread-safe."""

    def __init__(self, max_entries: int = 512) -> None:
        if max_entries < 1:
            raise ValueError("max_entries doit être >= 1")
        self._max_entries = max_entries
        self._entries: OrderedDict[str, _CacheEntry] = OrderedDict()
        self._lock = threading.RLock()
        self._hits = 0
        self._misses = 0

    def get(self, key: str) -> Any | None:
        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                self._misses += 1
                return None
            if entry.expires_at <= now:
                del self._entries[key]
                self._misses += 1
                return None
            self._entries.move_to_end(key)
            self._hits += 1
            return entry.value

    def set(self, key: str, value: Any, ttl_seconds: int) -> None:
        if ttl_seconds <= 0:
            self.delete(key)
            return
        expires_at = time.monotonic() + ttl_seconds
        with self._lock:
            self._entries[key] = _CacheEntry(value=value, expires_at=expires_at)
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def delete(self, key: str) -> None:
        with self._lock:
            self._entries.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._hits = 0
            self._misses = 0

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "size": len(self._entries),
                "max_entries": self._max_entries,
                "hits": self._hits,
                "misses": self._misses,
            }
