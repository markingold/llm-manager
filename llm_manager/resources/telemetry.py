from __future__ import annotations

import csv
import io
import os
import subprocess
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _host_memory() -> dict[str, int | None]:
    values: dict[str, int] = {}
    try:
        with open("/proc/meminfo", encoding="utf-8") as handle:
            for line in handle:
                key, _, raw = line.partition(":")
                token = raw.strip().split()[0] if raw.strip() else ""
                if token.isdigit():
                    values[key] = int(token) // 1024
    except OSError:
        pass
    total = values.get("MemTotal")
    available = values.get("MemAvailable")
    swap_total = values.get("SwapTotal")
    swap_free = values.get("SwapFree")
    return {
        "total_mib": total,
        "available_mib": available,
        "used_mib": max(0, total - available) if total is not None and available is not None else None,
        "swap_total_mib": swap_total,
        "swap_used_mib": max(0, swap_total - swap_free) if swap_total is not None and swap_free is not None else None,
    }


class NvidiaSmiProvider:
    """Bounded, circuit-breakable NVIDIA telemetry provider.

    Popen is used instead of subprocess.run so a timed-out WSL/DXG probe can be
    abandoned without blocking a caller waiting for an uninterruptible child.
    The collector circuit breaker prevents another probe until its backoff ends.
    """

    name = "nvidia-smi"

    def __init__(self, timeout_seconds: float = 3.0):
        self.timeout_seconds = max(0.2, float(timeout_seconds))

    def collect(self) -> list[dict[str, Any]]:
        command = [
            "nvidia-smi",
            "--query-gpu=index,uuid,name,memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu,power.draw",
            "--format=csv,noheader,nounits",
        ]
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            stdout, stderr = process.communicate(timeout=self.timeout_seconds)
        except subprocess.TimeoutExpired as exc:
            try:
                process.kill()
            except OSError:
                pass
            raise TimeoutError(f"nvidia-smi exceeded {self.timeout_seconds:.1f}s") from exc
        if process.returncode != 0:
            raise RuntimeError((stderr or "nvidia-smi failed").strip()[-500:])
        rows: list[dict[str, Any]] = []
        for columns in csv.reader(io.StringIO(stdout)):
            if len(columns) < 9:
                continue
            cleaned = [value.strip() for value in columns]
            try:
                rows.append(
                    {
                        "physical_index": int(cleaned[0]),
                        "uuid": cleaned[1],
                        "name": cleaned[2],
                        "total_memory_mib": int(float(cleaned[3])),
                        "used_memory_mib": int(float(cleaned[4])),
                        "free_memory_mib": int(float(cleaned[5])),
                        "utilization_percent": int(float(cleaned[6])),
                        "temperature_c": int(float(cleaned[7])),
                        "power_watts": float(cleaned[8]),
                    }
                )
            except ValueError:
                continue
        if not rows:
            raise RuntimeError("nvidia-smi returned no parseable GPU rows")
        return rows


class TelemetryCollector:
    def __init__(
        self,
        configured_devices: Callable[[], list[dict[str, Any]]],
        *,
        provider: Any | None = None,
        cache_seconds: float = 2.0,
        failure_threshold: int = 1,
        base_backoff_seconds: float = 15.0,
        max_backoff_seconds: float = 300.0,
    ):
        self._configured_devices = configured_devices
        self.provider = provider or NvidiaSmiProvider(float(os.getenv("LLM_RESOURCE_GPU_PROBE_TIMEOUT", "3")))
        self.cache_seconds = max(0.1, float(cache_seconds))
        self.failure_threshold = max(1, int(failure_threshold))
        self.base_backoff_seconds = max(1.0, float(base_backoff_seconds))
        self.max_backoff_seconds = max(self.base_backoff_seconds, float(max_backoff_seconds))
        self._lock = threading.RLock()
        self._last: dict[str, Any] | None = None
        self._last_monotonic = 0.0
        self._failures = 0
        self._opened_until = 0.0
        self._probe_running = False

    def snapshot(self, *, force: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            if self._last is not None and not force and now - self._last_monotonic < self.cache_seconds:
                return dict(self._last)
            if self._probe_running:
                return self._stale_snapshot("probe_in_progress")
            if now < self._opened_until:
                return self._stale_snapshot("circuit_open")
            self._probe_running = True
        try:
            gpu_rows = self.provider.collect()
            snapshot = self._compose(gpu_rows, confidence="verified", provider_error=None)
        except Exception as exc:
            with self._lock:
                self._failures += 1
                if self._failures >= self.failure_threshold:
                    exponent = min(8, self._failures - self.failure_threshold)
                    self._opened_until = now + min(self.max_backoff_seconds, self.base_backoff_seconds * (2**exponent))
            snapshot = self._compose([], confidence="partial", provider_error=str(exc))
        else:
            with self._lock:
                self._failures = 0
                self._opened_until = 0.0
        finally:
            with self._lock:
                self._probe_running = False
        with self._lock:
            self._last = snapshot
            self._last_monotonic = time.monotonic()
            return dict(snapshot)

    def _compose(self, gpu_rows: list[dict[str, Any]], *, confidence: str, provider_error: str | None) -> dict[str, Any]:
        by_index = {int(row["physical_index"]): dict(row) for row in gpu_rows if row.get("physical_index") is not None}
        devices = []
        for configured in self._configured_devices():
            if str(configured.get("kind")) != "cuda":
                continue
            physical_index = configured.get("physical_index")
            observed = by_index.get(int(physical_index)) if physical_index is not None else None
            total = int((observed or {}).get("total_memory_mib") or configured.get("total_memory_mib") or 0)
            reserve = int(configured.get("safety_reserve_mib") or 0)
            devices.append(
                {
                    "device_id": str(configured["id"]),
                    "physical_index": physical_index,
                    "uuid": (observed or {}).get("uuid"),
                    "name": (observed or {}).get("name") or configured.get("name"),
                    "total_memory_mib": total,
                    "schedulable_memory_mib": max(0, total - reserve),
                    "safety_reserve_mib": reserve,
                    "used_memory_mib": (observed or {}).get("used_memory_mib"),
                    "free_memory_mib": (observed or {}).get("free_memory_mib"),
                    "utilization_percent": (observed or {}).get("utilization_percent"),
                    "temperature_c": (observed or {}).get("temperature_c"),
                    "power_watts": (observed or {}).get("power_watts"),
                    "telemetry_confidence": confidence if observed else "partial",
                }
            )
        return {
            "observed_at": _utc_now(),
            "confidence": confidence,
            "provider": getattr(self.provider, "name", self.provider.__class__.__name__),
            "provider_error": provider_error,
            "circuit": {
                "state": "open" if self._opened_until > time.monotonic() else "closed",
                "failure_count": self._failures,
                "retry_after_seconds": max(0, round(self._opened_until - time.monotonic(), 3)),
            },
            "host_memory": _host_memory(),
            "devices": devices,
        }

    def _stale_snapshot(self, reason: str) -> dict[str, Any]:
        if self._last is None:
            return self._compose([], confidence="stale", provider_error=reason)
        snapshot = dict(self._last)
        snapshot["confidence"] = "stale"
        snapshot["stale_reason"] = reason
        snapshot["circuit"] = {
            "state": "open" if self._opened_until > time.monotonic() else "half-open",
            "failure_count": self._failures,
            "retry_after_seconds": max(0, round(self._opened_until - time.monotonic(), 3)),
        }
        return snapshot

    def reset(self) -> None:
        with self._lock:
            self._last = None
            self._last_monotonic = 0.0
            self._failures = 0
            self._opened_until = 0.0
            self._probe_running = False
