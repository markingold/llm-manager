from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from urllib.parse import urlsplit


class RuntimeDrainingError(RuntimeError):
    """Raised when new work targets a runtime that is draining."""


def normalize_endpoint(endpoint: str) -> str:
    raw = str(endpoint or "").strip().rstrip("/")
    if not raw:
        return raw
    parsed = urlsplit(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return raw
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{parsed.path.rstrip('/')}"


@dataclass
class _Activity:
    accepting: bool = True
    in_flight: int = 0
    last_activity: float = 0.0


class ActivityRegistry:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._entries: dict[str, _Activity] = {}

    def set_accepting(self, endpoint: str, accepting: bool) -> None:
        key = normalize_endpoint(endpoint)
        if not key:
            return
        with self._lock:
            entry = self._entries.setdefault(key, _Activity())
            entry.accepting = bool(accepting)

    @contextmanager
    def track(self, endpoint: str):
        key = normalize_endpoint(endpoint)
        if not key:
            yield
            return
        with self._lock:
            entry = self._entries.setdefault(key, _Activity())
            if not entry.accepting:
                raise RuntimeDrainingError(f"local runtime {key} is draining")
            entry.in_flight += 1
            entry.last_activity = time.time()
        try:
            yield
        finally:
            with self._lock:
                entry = self._entries.setdefault(key, _Activity())
                entry.in_flight = max(0, entry.in_flight - 1)
                entry.last_activity = time.time()

    def snapshot(self, endpoint: str | None = None) -> dict:
        with self._lock:
            if endpoint is not None:
                key = normalize_endpoint(endpoint)
                entry = self._entries.get(key, _Activity())
                return {
                    "endpoint": key,
                    "accepting": entry.accepting,
                    "in_flight": entry.in_flight,
                    "last_activity_ts": entry.last_activity or None,
                }
            return {
                key: {
                    "accepting": entry.accepting,
                    "in_flight": entry.in_flight,
                    "last_activity_ts": entry.last_activity or None,
                }
                for key, entry in self._entries.items()
            }

    def reset(self) -> None:
        with self._lock:
            self._entries.clear()


ACTIVITY = ActivityRegistry()
