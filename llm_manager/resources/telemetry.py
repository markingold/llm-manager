from __future__ import annotations

import csv
import io
import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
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
        self._process_errors: dict[str, tuple[float, str]] = {}

    @staticmethod
    def _parse(stdout: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for columns in csv.reader(io.StringIO(stdout), skipinitialspace=True):
            if len(columns) < 10:
                continue
            cleaned = [value.strip() for value in columns]
            try:
                rows.append(
                    {
                        "physical_index": int(cleaned[0]),
                        "uuid": cleaned[1],
                        "pci_bus_id": cleaned[2],
                        "name": cleaned[3],
                        "total_memory_mib": int(float(cleaned[4])),
                        "used_memory_mib": int(float(cleaned[5])),
                        "free_memory_mib": int(float(cleaned[6])),
                        "utilization_percent": int(float(cleaned[7])),
                        "temperature_c": int(float(cleaned[8])),
                        "power_watts": float(cleaned[9]),
                    }
                )
            except ValueError:
                continue
        return rows

    @staticmethod
    def _process_details(pid: int) -> dict[str, Any]:
        """Read only process identity, never command arguments or environment."""
        details: dict[str, Any] = {}
        root = Path("/proc") / str(pid)
        try:
            details["process_name"] = (root / "comm").read_text().strip()
        except OSError:
            pass
        try:
            for line in (root / "cgroup").read_text().splitlines():
                for component in reversed(line.split(":", 2)[-1].split("/")):
                    if component.endswith(".service"):
                        details["unit_name"] = component
                        return details
        except OSError:
            pass
        return details

    @classmethod
    def _parse_processes(cls, stdout: str) -> list[dict[str, Any]]:
        rows = {}
        for columns in csv.reader(io.StringIO(stdout), skipinitialspace=True):
            if len(columns) < 4:
                continue
            uuid, raw_pid, name, memory = (value.strip() for value in columns[:4])
            try:
                pid = int(raw_pid)
                if pid <= 0 or not uuid.startswith("GPU-"):
                    continue
            except ValueError:
                continue
            try:
                used = max(0, int(float(memory)))
            except (ValueError, OverflowError):
                used = None
            details = cls._process_details(pid)
            rows[(uuid, pid)] = {
                "gpu_uuid": uuid,
                "pid": pid,
                "process_name": details.get("process_name") or name or "Unknown process",
                "unit_name": details.get("unit_name"),
                "used_memory_mib": used,
            }
        return list(rows.values())

    def _query(self, query: str, selector: str | int | None = None) -> tuple[str, str, int]:
        command = [
            "nvidia-smi",
        ]
        if selector not in (None, ""):
            command.extend(["--id", str(selector)])
        command.extend([
            query,
            "--format=csv,noheader,nounits",
        ])
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            stdout, stderr = process.communicate(timeout=self.timeout_seconds)
        except subprocess.TimeoutExpired as exc:
            try:
                process.kill()
            except OSError:
                pass
            raise TimeoutError(f"nvidia-smi exceeded {self.timeout_seconds:.1f}s") from exc
        return stdout, stderr, process.returncode

    def _run(self, selector: str | int | None = None) -> list[dict[str, Any]]:
        stdout, stderr, returncode = self._query(
            "--query-gpu=index,uuid,pci.bus_id,name,memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu,power.draw",
            selector,
        )
        rows = self._parse(stdout)
        # Some NVIDIA builds return a non-zero status for one lost adapter but
        # still print valid rows for surviving adapters. Preserve those rows.
        if returncode != 0 and not rows:
            raise RuntimeError((stderr or stdout or "nvidia-smi failed").strip()[-500:])
        if not rows:
            raise RuntimeError("nvidia-smi returned no parseable GPU rows")
        # Process reporting is optional (notably on WSL/WDDM). A failed process
        # query must not invalidate otherwise healthy capacity measurements.
        process_key = str(selector) if selector is not None else "all"
        retry_after, last_error = self._process_errors.get(process_key, (0.0, ""))
        if time.monotonic() < retry_after:
            for row in rows:
                row.update(processes=[], process_telemetry_status="unavailable", process_telemetry_error=last_error)
            return rows
        try:
            stdout, stderr, returncode = self._query(
                "--query-compute-apps=gpu_uuid,pid,process_name,used_gpu_memory", selector
            )
            if returncode != 0:
                raise RuntimeError((stderr or stdout or "GPU process query failed").strip()[-500:])
            processes = self._parse_processes(stdout)
            self._process_errors.pop(process_key, None)
            for row in rows:
                row["processes"] = [item for item in processes if item["gpu_uuid"] == row["uuid"]]
                row["process_telemetry_status"] = "partial" if any(
                    item["used_memory_mib"] is None for item in row["processes"]
                ) else "available"
        except Exception as exc:
            self._process_errors[process_key] = (time.monotonic() + 30.0, str(exc))
            for row in rows:
                row.update(processes=[], process_telemetry_status="unavailable", process_telemetry_error=str(exc))
        return rows

    def collect(self) -> list[dict[str, Any]]:
        return self._run()

    def collect_device(self, configured: dict[str, Any]) -> dict[str, Any]:
        selector = configured.get("uuid") or configured.get("physical_index")
        rows = self._run(selector)
        expected_uuid = str(configured.get("uuid") or "").strip()
        if expected_uuid:
            for row in rows:
                if str(row.get("uuid") or "") == expected_uuid:
                    return row
            raise RuntimeError(f"configured GPU {expected_uuid} was not returned by nvidia-smi")
        return rows[0]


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
        self._device_failures: dict[str, int] = {}
        self._device_opened_until: dict[str, float] = {}
        self._device_last: dict[str, dict[str, Any]] = {}

    @staticmethod
    def _health_from_error(error: str) -> str:
        value = str(error or "").lower()
        if "gpu is lost" in value or "fallen off" in value or "unknown error" in value:
            return "lost"
        if "not found" in value or "no devices were found" in value or "not returned" in value:
            return "missing"
        if "timed out" in value:
            return "degraded"
        return "unavailable"

    def _collect_devices(self, configured: list[dict[str, Any]], now: float) -> tuple[list[dict[str, Any]], dict[str, str]]:
        rows: list[dict[str, Any]] = []
        errors: dict[str, str] = {}
        ready: list[dict[str, Any]] = []
        for item in configured:
            device_id = str(item["id"])
            if now < self._device_opened_until.get(device_id, 0.0):
                errors[device_id] = "device telemetry circuit is open"
                continue
            ready.append(item)

        def collect(item: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
            return item, self.provider.collect_device(item)

        if ready:
            with ThreadPoolExecutor(max_workers=min(8, len(ready))) as executor:
                futures = {executor.submit(collect, item): item for item in ready}
                for future in as_completed(futures):
                    item = futures[future]
                    device_id = str(item["id"])
                    try:
                        _, observed = future.result()
                    except Exception as exc:
                        failures = self._device_failures.get(device_id, 0) + 1
                        self._device_failures[device_id] = failures
                        if failures >= self.failure_threshold:
                            exponent = min(8, failures - self.failure_threshold)
                            self._device_opened_until[device_id] = now + min(
                                self.max_backoff_seconds,
                                self.base_backoff_seconds * (2**exponent),
                            )
                        errors[device_id] = str(exc)
                    else:
                        normalized = dict(observed)
                        normalized["device_id"] = device_id
                        rows.append(normalized)
                        self._device_last[device_id] = normalized
                        self._device_failures[device_id] = 0
                        self._device_opened_until[device_id] = 0.0
        return rows, errors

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
            configured = [row for row in self._configured_devices() if str(row.get("kind")) == "cuda"]
            if callable(getattr(self.provider, "collect_device", None)):
                gpu_rows, device_errors = self._collect_devices(configured, now)
                confidence = "verified" if len(gpu_rows) == len(configured) else ("partial" if gpu_rows else "stale")
                provider_error = "; ".join(f"{key}: {value}" for key, value in sorted(device_errors.items())) or None
                snapshot = self._compose(
                    gpu_rows,
                    confidence=confidence,
                    provider_error=provider_error,
                    device_errors=device_errors,
                )
                if gpu_rows:
                    with self._lock:
                        self._failures = 0
                        self._opened_until = 0.0
                else:
                    raise RuntimeError(provider_error or "no GPU telemetry was available")
            else:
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

    def _compose(
        self,
        gpu_rows: list[dict[str, Any]],
        *,
        confidence: str,
        provider_error: str | None,
        device_errors: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        by_index = {int(row["physical_index"]): dict(row) for row in gpu_rows if row.get("physical_index") is not None}
        by_uuid = {str(row["uuid"]): dict(row) for row in gpu_rows if row.get("uuid")}
        by_id = {str(row["device_id"]): dict(row) for row in gpu_rows if row.get("device_id")}
        device_errors = device_errors or {}
        devices = []
        for configured in self._configured_devices():
            if str(configured.get("kind")) != "cuda":
                continue
            physical_index = configured.get("physical_index")
            configured_uuid = str(configured.get("uuid") or "")
            observed = by_id.get(str(configured["id"])) or by_uuid.get(configured_uuid)
            if observed is None and physical_index is not None:
                observed = by_index.get(int(physical_index))
            total = int((observed or {}).get("total_memory_mib") or configured.get("total_memory_mib") or 0)
            reserve = int(configured.get("safety_reserve_mib") or 0)
            error = str(device_errors.get(str(configured["id"])) or "")
            health = "healthy" if observed else self._health_from_error(error or provider_error or "unavailable")
            devices.append(
                {
                    "device_id": str(configured["id"]),
                    "physical_index": physical_index,
                    "uuid": (observed or {}).get("uuid") or configured.get("uuid"),
                    "pci_bus_id": (observed or {}).get("pci_bus_id") or configured.get("pci_bus_id"),
                    "name": (observed or {}).get("name") or configured.get("name"),
                    "total_memory_mib": total,
                    "schedulable_memory_mib": max(0, total - reserve),
                    "safety_reserve_mib": reserve,
                    "used_memory_mib": (observed or {}).get("used_memory_mib"),
                    "free_memory_mib": (observed or {}).get("free_memory_mib"),
                    "utilization_percent": (observed or {}).get("utilization_percent"),
                    "temperature_c": (observed or {}).get("temperature_c"),
                    "power_watts": (observed or {}).get("power_watts"),
                    "processes": (observed or {}).get("processes", []),
                    "process_telemetry_status": (observed or {}).get("process_telemetry_status", "unavailable"),
                    "process_telemetry_error": (observed or {}).get("process_telemetry_error"),
                    "telemetry_confidence": confidence if observed else "partial",
                    "health_state": health,
                    "health_reason": error or None,
                    "schedulable": bool(observed and health == "healthy"),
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
                "devices": {
                    key: {
                        "state": "open" if value > time.monotonic() else "closed",
                        "failure_count": self._device_failures.get(key, 0),
                        "retry_after_seconds": max(0, round(value - time.monotonic(), 3)),
                    }
                    for key, value in self._device_opened_until.items()
                },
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
        snapshot["devices"] = [
            {
                **dict(device),
                "telemetry_confidence": "stale",
                "process_telemetry_status": "stale",
                "schedulable": False,
                "health_reason": str(device.get("health_reason") or reason),
            }
            for device in snapshot.get("devices", [])
        ]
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
            self._device_failures.clear()
            self._device_opened_until.clear()
            self._device_last.clear()
