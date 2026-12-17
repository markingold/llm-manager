from __future__ import annotations

import itertools
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .activity import ACTIVITY
from .lifecycle import LifecycleManager
from .registry import RegistryError, WorkloadRegistry
from .schemas import (
    TERMINAL_REQUEST_STATES,
    BenchmarkSessionCreate,
    HeartbeatRequest,
    LeaseAction,
    MeasurementCreate,
    ProfileUpsert,
    RequestState,
    ResourceRequestCreate,
    RuntimeRegistration,
)
from .store import ResourceConflict, ResourceNotFound, ResourceStore, utc_now
from .telemetry import TelemetryCollector


class ResourceManagerDisabled(RuntimeError):
    def __init__(self, action: str):
        super().__init__(f"resource manager is disabled; {action} was not attempted")
        self.action = action


class ResourceBroker:
    def __init__(
        self,
        database_path: Path,
        registry_path: Path,
        *,
        telemetry: TelemetryCollector | None = None,
        lifecycle: LifecycleManager | None = None,
    ):
        self.registry = WorkloadRegistry.load(Path(registry_path))
        self.store = ResourceStore(Path(database_path))
        self.store.sync_registry(self.registry)
        self.telemetry = telemetry or TelemetryCollector(self.registry.devices)
        self.lifecycle = lifecycle or LifecycleManager(
            self.registry,
            self.store,
            mutation_allowed=self.is_enabled,
        )
        self._schedule_lock = threading.RLock()
        self._discovery_lock = threading.RLock()
        self._observation_lock = threading.RLock()
        self._observations: dict[str, dict[str, Any]] = {}
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        self._enable_not_before = 0.0
        self._last_discovery_monotonic = 0.0
        self._sync_instances()

    def is_enabled(self) -> bool:
        return bool(self.store.get_control()["manager_enabled"])

    def _require_enabled(self, action: str) -> None:
        if not self.is_enabled():
            raise ResourceManagerDisabled(action)

    def control_status(self) -> dict[str, Any]:
        control = self.store.get_control()
        configured_automatic = bool(self.registry.policy.get("automatic_lifecycle_enabled"))
        worker_running = bool(self._worker and self._worker.is_alive())
        return {
            **control,
            "configured_automatic_lifecycle_enabled": configured_automatic,
            "effective_automatic_lifecycle_enabled": bool(
                control["manager_enabled"] and configured_automatic and worker_running
            ),
            "worker_running": worker_running,
            "disabled_behavior": "passive_telemetry_no_admission_no_lifecycle_mutation",
        }

    def set_control(
        self,
        enabled: bool,
        *,
        expected_version: int | None,
        actor: str,
        reason: str,
    ) -> dict[str, Any]:
        with self._schedule_lock:
            control = self.store.update_control(
                enabled,
                expected_version=expected_version,
                actor=actor,
                reason=reason,
            )
            if control["manager_enabled"]:
                grace = max(0.0, float(os.getenv("LLM_RESOURCE_ENABLE_GRACE_SECONDS", "10")))
                self._enable_not_before = time.monotonic() + grace
            else:
                self._stop.set()
        if control["manager_enabled"]:
            try:
                self.start()
            except Exception:
                self.store.update_control(
                    False,
                    expected_version=int(control["version"]),
                    actor="resource-manager",
                    reason="Enable transition rolled back because scheduler initialization failed",
                )
                self.stop()
                raise
        else:
            self.stop()
        return self.control_status()

    def _sync_instances(self) -> None:
        for configured in self.registry.instances():
            definition = self.registry.runtime(configured["runtime_id"])
            try:
                existing = self.store.get_runtime(configured["id"])
            except ResourceNotFound:
                existing = {}
            self.store.upsert_runtime(
                RuntimeRegistration(
                    runtime_id=configured["id"],
                    definition_id=definition["id"],
                    definition_revision=definition["revision"],
                    devices=configured["devices"],
                    model_identity=existing.get("model_identity") or configured.get("model_identity"),
                    endpoint=configured.get("endpoint"),
                    unit_name=configured.get("unit_name"),
                    observed_state=existing.get("observed_state") or "unknown",
                    desired_state=existing.get("desired_state") or configured.get("desired_state") or "stopped",
                    accepting_work=bool(existing.get("accepting_work")),
                    pinned=bool(existing.get("pinned")),
                    preemptible=bool(configured.get("preemptible", False)),
                    configuration_fingerprint=existing.get("configuration_fingerprint"),
                )
            )

    def start(self) -> bool:
        with self._schedule_lock:
            if not self.is_enabled():
                return False
            if self._worker and self._worker.is_alive():
                return True
            self._stop.clear()
            self._worker = threading.Thread(target=self._loop, daemon=True, name="llm-resource-scheduler")
            self._worker.start()
            return True

    def stop(self) -> None:
        self._stop.set()
        worker = self._worker
        if worker and worker.is_alive():
            worker.join(timeout=3)
        self._worker = None

    def _loop(self) -> None:
        interval = max(0.5, float(os.getenv("LLM_RESOURCE_SCHEDULER_INTERVAL_SECONDS", "2")))
        while not self._stop.wait(interval):
            if time.monotonic() < self._enable_not_before:
                continue
            try:
                self.tick()
            except ResourceManagerDisabled:
                self._stop.set()
                return
            except Exception:
                # API state and structured resource events retain actionable
                # failures. A scheduler iteration must never kill the worker.
                continue

    def reconcile(self) -> dict[str, Any]:
        self._require_enabled("reconciliation")
        expired = self.store.expire_stale_leases()
        discovery = self.discover_runtimes()
        scheduled = self.tick()
        return {"expired_leases": expired, "runtime_discovery": discovery, "scheduler": scheduled}

    def refresh_runtime_discovery(self, *, force: bool = False) -> dict[str, Any] | None:
        """Keep durable runtime ownership close to systemd/endpoint reality."""
        interval = max(1.0, float(os.getenv("LLM_RESOURCE_DISCOVERY_INTERVAL_SECONDS", "10")))
        now = time.monotonic()
        if not force and now - self._last_discovery_monotonic < interval:
            return None
        with self._discovery_lock:
            now = time.monotonic()
            if not force and now - self._last_discovery_monotonic < interval:
                return None
            result = self.discover_runtimes()
            self._last_discovery_monotonic = time.monotonic()
            return result

    def discover_runtimes(self) -> dict[str, Any]:
        with self._discovery_lock:
            return self._discover_runtimes()

    def _discover_runtimes(self) -> dict[str, Any]:
        configured = self.registry.instances()
        results: list[dict[str, Any]] = []

        def probe(instance: dict[str, Any]) -> dict[str, Any]:
            definition = self.registry.runtime(instance["runtime_id"])
            probe_instance = getattr(self.lifecycle, "probe_instance", None)
            result = (
                probe_instance(definition, instance)
                if callable(probe_instance)
                else self.lifecycle.probe(definition, instance.get("endpoint"))
            )
            activity = ACTIVITY.snapshot(instance.get("endpoint") or "")
            try:
                existing = self.store.get_runtime(instance["id"])
            except ResourceNotFound:
                existing = {}
            row = self.store.upsert_runtime(
                {
                    "runtime_id": instance["id"],
                    "definition_id": definition["id"],
                    "definition_revision": definition["revision"],
                    "devices": instance["devices"],
                    "model_identity": result.identity or instance.get("model_identity"),
                    "endpoint": instance.get("endpoint"),
                    "unit_name": instance.get("unit_name"),
                    "observed_state": "ready" if result.ready else ("unknown" if result.uncertain else "stopped"),
                    "desired_state": existing.get("desired_state") or instance.get("desired_state") or "stopped",
                    "accepting_work": bool(result.ready and activity.get("accepting", True)),
                    "pinned": bool(existing.get("pinned")),
                    "preemptible": bool(instance.get("preemptible", False)),
                    "configuration_fingerprint": existing.get("configuration_fingerprint"),
                }
            )
            self.store.update_runtime(
                row["runtime_id"],
                in_flight=int(activity.get("in_flight") or 0),
                last_activity_at=(
                    time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(activity["last_activity_ts"])))
                    if activity.get("last_activity_ts")
                    else row.get("last_activity_at")
                ),
            )
            return {
                "runtime_id": instance["id"],
                "ready": result.ready,
                "identity": result.identity,
                "detail": result.detail,
            }

        with ThreadPoolExecutor(max_workers=min(8, max(1, len(configured)))) as executor:
            futures = [executor.submit(probe, instance) for instance in configured]
            for future in as_completed(futures):
                try:
                    results.append(future.result())
                except Exception as exc:
                    results.append({"ready": False, "detail": str(exc)})
        return {
            "checked_at": utc_now(),
            "ready": sum(1 for row in results if row.get("ready")),
            "unavailable": sum(1 for row in results if not row.get("ready")),
            "runtimes": sorted(results, key=lambda row: str(row.get("runtime_id") or "")),
        }

    def topology(self, *, refresh: bool = False) -> dict[str, Any]:
        self.refresh_runtime_discovery(force=refresh)
        telemetry = self.telemetry.snapshot(force=refresh)
        observed = {str(row["device_id"]): row for row in telemetry.get("devices", [])}
        reserved = self.store.active_reserved_by_device()
        runtimes = self.runtime_views()
        by_unit: dict[str, list[dict[str, Any]]] = {}
        for runtime in runtimes:
            if runtime.get("unit_name"):
                by_unit.setdefault(runtime["unit_name"], []).append(runtime)
        devices = []
        for row in self.store.list_devices():
            device_id = str(row["device_id"])
            measurement = observed.get(device_id, {})
            health = str(measurement.get("health_state") or "").strip().lower()
            if not health:
                health = "healthy" if measurement.get("telemetry_confidence") == "verified" else "degraded"
            self.store.update_device_health(device_id, health, measurement.get("uuid"))
            processes = []
            for process in measurement.get("processes", []):
                matches = by_unit.get(process.get("unit_name"), [])
                runtime = matches[0] if len(matches) == 1 else None
                processes.append({
                    **process,
                    "runtime_id": runtime["runtime_id"] if runtime else None,
                    "model_identity": runtime.get("model_identity") if runtime else None,
                })
            devices.append(
                {
                    **row,
                    "health_state": health,
                    "uuid": measurement.get("uuid") or row.get("uuid"),
                    "telemetry": measurement,
                    "allocation": reserved.get(device_id, {"reserved_memory_mib": 0, "exclusive": False}),
                    "processes": processes,
                    "runtimes": [runtime for runtime in runtimes if device_id in runtime["devices"]],
                }
            )
        return {
            "observed_at": telemetry.get("observed_at"),
            "telemetry_confidence": telemetry.get("confidence"),
            "telemetry_provider": telemetry.get("provider"),
            "telemetry_error": telemetry.get("provider_error"),
            "telemetry_circuit": telemetry.get("circuit"),
            "host_memory": telemetry.get("host_memory"),
            "devices": devices,
            "activity": ACTIVITY.snapshot(),
            "runtimes": runtimes,
        }

    def _unload_blocker(self, runtime: dict[str, Any], allocations: list[dict[str, Any]]) -> str | None:
        if not self.is_enabled():
            return "Enable the resource manager to unload runtimes."
        if runtime.get("pinned"):
            return "Runtime is pinned."
        if not runtime.get("preemptible"):
            return "Runtime is not configured to allow unloading."
        if runtime.get("observed_state") in {"starting", "loading", "draining"}:
            return "Runtime is changing state."
        if runtime.get("observed_state") == "stopped":
            return "Runtime is already stopped."
        if any(
            row.get("runtime_instance_id") == runtime["runtime_id"]
            or (runtime.get("endpoint") and row.get("endpoint") == runtime["endpoint"])
            for row in allocations
        ):
            return "Runtime has an active or quarantined resource allocation."
        activity = ACTIVITY.snapshot(runtime.get("endpoint") or "")
        if max(int(runtime.get("in_flight") or 0), int(activity.get("in_flight") or 0)) > 0:
            return "Runtime is processing a request."
        definition = self.registry.runtime(runtime["definition_id"])
        if definition.get("unload_path") and runtime.get("endpoint"):
            return None
        if (
            self.registry.policy.get("automatic_lifecycle_enabled")
            and definition.get("automatic_lifecycle")
            and definition.get("lifecycle") == "systemd"
            and runtime.get("unit_name") in definition.get("unit_allowlist", [])
        ):
            return None
        return "No enabled unload adapter is registered."

    def runtime_views(self) -> list[dict[str, Any]]:
        allocations = self.store.list_allocations(active_only=True)
        rows = self.store.list_runtimes()
        for runtime in rows:
            runtime["unload_blocked_reason"] = self._unload_blocker(runtime, allocations)
            runtime["can_unload"] = runtime["unload_blocked_reason"] is None
        return rows

    def unload_runtime(self, runtime_id: str) -> dict[str, Any]:
        # Serialize against scheduling and passive discovery, including the
        # final idle check. Never accept a PID, endpoint, or unit from the UI.
        with self._schedule_lock, self._discovery_lock:
            self._require_enabled("runtime unload")
            runtime = self.store.get_runtime(runtime_id)
            reason = self._unload_blocker(runtime, self.store.list_allocations(active_only=True))
            if reason:
                raise ResourceConflict(reason)
            endpoint = runtime.get("endpoint") or ""
            accepting = ACTIVITY.snapshot(endpoint)["accepting"]
            try:
                drained = self.lifecycle.begin_drain(runtime)
            except Exception:
                ACTIVITY.set_accepting(endpoint, accepting)
                raise
            if not drained:
                ACTIVITY.set_accepting(endpoint, accepting)
                raise ResourceConflict("Runtime is busy or its idle state could not be verified.")
            # Persist operator intent before releasing memory so neither
            # discovery nor an API restart resurrects a manually unloaded model.
            self.store.update_runtime(runtime_id, desired_state="stopped")
            try:
                result = self.lifecycle.unload(runtime)
                if not result.ready:
                    raise ResourceConflict(f"Runtime unload failed: {result.detail}")
            except Exception as exc:
                self.store.update_runtime(runtime_id, observed_state="unknown", accepting_work=False)
                raise ResourceConflict(f"Runtime unload could not be verified: {exc}") from exc
            updated = self.store.update_runtime(runtime_id, model_identity=None, accepting_work=False)
            with self.store.connect() as connection, connection:
                self.store._event(
                    connection, event_type="runtime_unloaded", actor="operator", runtime_id=runtime_id,
                    before=runtime["observed_state"], after=updated["observed_state"],
                    details={"model_identity": runtime.get("model_identity"), "unit_name": runtime.get("unit_name")},
                )
            self.telemetry.snapshot(force=True)
            return {"ok": True, "runtime": updated}

    def create_request(self, payload: ResourceRequestCreate, *, schedule: bool = True) -> dict[str, Any]:
        self._require_enabled("resource admission")
        workload = self.registry.workload(payload.workload.id, payload.workload.revision)
        shape = self.registry.validate_shape(workload, payload.shape)
        priority_class = payload.priority_class or str(workload["priority_class"])
        priority_value = self.registry.priority_value(priority_class)
        existing = self.store.find_client_request(payload.client_id, payload.client_request_id)
        if existing is None:
            total, client = self.store.pending_counts(payload.client_id)
            if total >= int(self.registry.policy.get("maximum_pending_requests") or 500):
                raise ResourceConflict("resource queue is at its configured pending-request limit")
            if client >= int(self.registry.policy.get("maximum_pending_requests_per_client") or 100):
                raise ResourceConflict("client is at its configured pending-request limit")
        request, created = self.store.create_request(
            payload,
            workload,
            shape,
            priority_class,
            priority_value,
        )
        if created and schedule:
            return self.schedule_request(request["request_id"])
        return self.store.get_request(request["request_id"])

    def create_benchmark_session(self, payload: BenchmarkSessionCreate) -> dict[str, Any]:
        request = self.create_request(
            ResourceRequestCreate(
                client_id="llm-manager-benchmark",
                client_request_id=payload.client_request_id,
                source_job={"kind": "benchmark", "id": payload.client_request_id},
                workload=payload.workload,
                shape=payload.shape,
                priority_class="benchmark",
            )
        )
        return {
            "request": request,
            "maximum_duration_seconds": payload.maximum_duration_seconds,
            "measurement_contract": {
                "source": "controlled",
                "required_outcome": "success",
                "required_telemetry_confidence": "verified",
                "promotion_minimum_samples": 3,
                "note": "Run the workload only while this fenced allocation is active, then record its profile measurement and release it.",
            },
        }

    def tick(self) -> dict[str, Any]:
        with self._schedule_lock:
            self._require_enabled("scheduler tick")
            expired = self.store.expire_stale_leases()
            self._sample_observations()
            pending = self.store.list_requests(
                states=["SUBMITTED", "PLANNING", "WAITING", "DRAINING", "PREPARING"], limit=100
            )
            pending.sort(key=self._queue_sort_key)
            scheduled: list[str] = []
            waiting: list[str] = []
            for request in pending:
                result = self.schedule_request(request["request_id"])
                if result["state"] == "READY":
                    scheduled.append(request["request_id"])
                elif result["state"] in {"WAITING", "DRAINING", "PREPARING"}:
                    waiting.append(request["request_id"])
            restored = self._restore_desired(pending_count=len(pending))
            return {"expired": expired, "scheduled": scheduled, "waiting": waiting, "restored": restored}

    def _restore_desired(self, *, pending_count: int) -> list[dict[str, Any]]:
        if not self.is_enabled() or pending_count or not bool(self.registry.policy.get("automatic_lifecycle_enabled")):
            return []
        results: list[dict[str, Any]] = []
        active_devices = set(self.store.active_reserved_by_device())
        for runtime in self.store.list_runtimes():
            if runtime["desired_state"] != "ready" or runtime["observed_state"] in {"ready", "loading", "starting"}:
                continue
            if active_devices.intersection(runtime["devices"]):
                continue
            conflicts = self._runtime_conflicts(runtime["devices"], runtime["definition_id"], runtime["runtime_id"])
            desired_conflicts = [row for row in conflicts if row.get("desired_state") == "ready"]
            if desired_conflicts:
                results.append(
                    {
                        "runtime_id": runtime["runtime_id"],
                        "ready": False,
                        "detail": "another desired resident already owns the device: "
                        + ",".join(row["runtime_id"] for row in desired_conflicts),
                    }
                )
                continue
            if conflicts and not self._drain_conflicts(conflicts):
                results.append({"runtime_id": runtime["runtime_id"], "ready": False, "detail": "conflicting runtime could not drain"})
                continue
            result = self.lifecycle.restore(runtime)
            results.append({"runtime_id": runtime["runtime_id"], "ready": result.ready, "detail": result.detail})
        return results

    def schedule_request(self, request_id: str, *, dry_run: bool = False) -> dict[str, Any]:
        with self._schedule_lock:
            self._require_enabled("request planning" if dry_run else "request scheduling")
            self.refresh_runtime_discovery()
            request = self.store.get_request(request_id)
            if request["state"] in TERMINAL_REQUEST_STATES or request.get("allocation"):
                return request
            if request.get("cancel_requested"):
                return self.store.cancel(request_id, actor="scheduler")
            self.store.update_request_state(
                request_id,
                RequestState.PLANNING.value,
                "PLANNING",
                "Evaluating resource profiles and device placement",
            )
            request = self.store.get_request(request_id)
            workload = self.registry.workload(request["workload"]["id"], request["workload"]["revision"])
            plan = self._plan(request, workload, prepare=not dry_run)
            if plan["state"] != "READY":
                if dry_run:
                    return {**request, "dry_run_plan": plan}
                terminal = plan["state"] in {"REJECTED", "FAILED"}
                return self.store.update_request_state(
                    request_id,
                    plan["state"],
                    plan["reason_code"],
                    plan["reason_message"],
                    terminal=terminal,
                )
            if dry_run:
                return {**request, "dry_run_plan": plan}
            try:
                allocated = self.store.allocate(
                    request_id,
                    profile_id=plan.get("profile_id"),
                    devices=plan["devices"],
                    predicted=plan["predicted"],
                    runtime_instance_id=plan.get("runtime_instance_id"),
                    endpoint=plan.get("endpoint"),
                    score=float(plan["score"]),
                    explanation=plan["explanation"],
                    owner_id=request["client_id"],
                    lease_ttl_seconds=int(self.registry.policy["lease_ttl_seconds"]),
                )
                self._begin_observation(allocated)
                return allocated
            except ResourceConflict as exc:
                return self.store.update_request_state(
                    request_id,
                    "WAITING",
                    "PLACEMENT_RACED",
                    f"Placement changed while allocating: {exc}",
                )

    def _plan(
        self,
        request: dict[str, Any],
        workload: dict[str, Any],
        *,
        prepare: bool = True,
    ) -> dict[str, Any]:
        placement = workload["placement"]
        requested_count = int(request["shape"].get("device_count") or placement["device_count"])
        runtime_definition = self.registry.runtime(workload["runtime_id"])
        if requested_count not in {int(value) for value in runtime_definition["supported_device_counts"]}:
            return self._decision("REJECTED", "UNSUPPORTED_DEVICE_COUNT", "Runtime does not support the requested device count")
        model_identity = str(request["shape"].get("model") or request["shape"].get("profile_id") or "")
        profile = self.store.find_profile(
            workload["id"],
            int(workload["revision"]),
            runtime_definition["id"],
            model_identity,
            request["shape"],
            requested_count,
        )
        if profile is None:
            profile = self.store.upsert_profile(
                ProfileUpsert(
                    workload={"id": workload["id"], "revision": workload["revision"]},
                    runtime_id=runtime_definition["id"],
                    model_identity=model_identity,
                    shape=request["shape"],
                    device_count=requested_count,
                    exclusive_gpu=bool(requested_count),
                    vram_peak_mib=23040 * requested_count,
                    ram_peak_mib=int(placement.get("minimum_available_ram_mib") or 0),
                    safety_margin=0,
                    confidence="conservative",
                )
            )
        if profile and profile["confidence"] == "unsafe":
            return self._decision("REJECTED", "PROFILE_UNSAFE", "The measured resource profile is marked unsafe")
        predicted = self._predicted_envelope(profile, workload, requested_count)
        telemetry = self.telemetry.snapshot()
        host = telemetry.get("host_memory") or {}
        available_ram = host.get("available_mib")
        minimum_ram = max(
            int(placement.get("minimum_available_ram_mib") or 0),
            int(predicted["ram_peak_mib"]) + int(self.registry.policy.get("host_ram_reserve_mib") or 0),
        )
        if available_ram is not None and int(available_ram) < minimum_ram:
            return self._decision(
                "WAITING",
                "INSUFFICIENT_HOST_RAM",
                f"Host has {available_ram} MiB available; this request requires {minimum_ram} MiB including reserve",
            )
        if requested_count == 0:
            instance = self.lifecycle.resolve_instance(
                runtime_definition,
                [],
                placement.get("runtime_instances"),
            )
            if not prepare:
                return {
                    **self._decision("READY", "PLACEMENT_FEASIBLE", "CPU runtime can be prepared"),
                    "profile_id": profile.get("profile_id") if profile else None,
                    "predicted": predicted,
                    "devices": [],
                    "runtime_instance_id": instance["runtime_id"] if instance else None,
                    "endpoint": instance.get("endpoint") if instance else None,
                    "score": 1000.0,
                    "explanation": {"placement": "cpu", "profile_confidence": predicted["confidence"]},
                }
            instance, probe = self.lifecycle.prepare(workload, [], request["shape"])
            if not probe.ready:
                return self._decision("WAITING", "CPU_RUNTIME_NOT_READY", probe.detail or "CPU runtime is not ready")
            return {
                **self._decision("READY", "PLACEMENT_READY", "CPU runtime is ready"),
                "profile_id": profile.get("profile_id") if profile else None,
                "predicted": predicted,
                "devices": [],
                "runtime_instance_id": instance["runtime_id"] if instance else None,
                "endpoint": probe.endpoint,
                "score": 1000.0,
                "explanation": {"placement": "cpu", "profile_confidence": predicted["confidence"]},
            }

        eligible_ids = placement.get("eligible_devices") or [row["device_id"] for row in self.store.list_devices()]
        observed = {str(row["device_id"]): row for row in telemetry.get("devices", [])}
        device_blockers: list[str] = []
        devices = [
            row
            for row in self.store.list_devices()
            if row["device_id"] in eligible_ids
            and row["kind"] == "cuda"
            and row["administrative_state"] == "online"
            and self._measurement_schedulable(observed.get(str(row["device_id"]), {}))
        ]
        for device_id in eligible_ids:
            measurement = observed.get(str(device_id), {})
            health = str(measurement.get("health_state") or "unknown")
            if not self._measurement_schedulable(measurement):
                detail = str(measurement.get("health_reason") or "fresh CUDA telemetry is unavailable")
                device_blockers.append(f"{device_id} is {health}: {detail}")
            elif measurement:
                self.store.update_device_health(str(device_id), "healthy", measurement.get("uuid"))
        if len(devices) < requested_count:
            code = "GPU_LOST" if any(" is lost:" in row for row in device_blockers) else "NO_HEALTHY_GPU"
            reason = " | ".join(device_blockers) or "Not enough eligible online and healthy GPU devices"
            return self._decision("WAITING", code, reason)
        allocations = self.store.active_reserved_by_device()
        candidates: list[dict[str, Any]] = []
        blockers: list[str] = []
        for candidate in itertools.combinations(devices, requested_count):
            candidate_ids = [str(row["device_id"]) for row in candidate]
            eligible_sets = placement.get("eligible_device_sets") or []
            if eligible_sets and candidate_ids not in eligible_sets:
                continue
            matching_runtime = self.lifecycle.resolve_instance(
                runtime_definition,
                candidate_ids,
                placement.get("runtime_instances"),
            )
            warm_resident = bool(
                matching_runtime
                and matching_runtime.get("observed_state") in {"ready", "idle"}
                and matching_runtime.get("model_identity")
            )
            conflict = self._runtime_conflicts(
                candidate_ids,
                runtime_definition["id"],
                matching_runtime["runtime_id"] if matching_runtime else None,
            )
            active = [
                row
                for row in conflict
                if row["pinned"] or not row.get("preemptible") or int(row.get("in_flight") or 0) > 0
            ]
            drainable = [row for row in conflict if row not in active]
            if active:
                blockers.append(
                    f"{','.join(candidate_ids)} has active/pinned runtimes: {','.join(row['runtime_id'] for row in active)}"
                )
                continue
            allocation_conflict = False
            capacity = []
            capacity_details = []
            for device in candidate:
                device_id = str(device["device_id"])
                current = allocations.get(device_id, {"reserved_memory_mib": 0, "exclusive": False})
                if bool(current["exclusive"]) or (bool(predicted["exclusive_gpu"]) and int(current["reserved_memory_mib"]) > 0):
                    allocation_conflict = True
                    blockers.append(f"{device_id} has an incompatible allocation")
                    break
                observed_free = observed.get(device_id, {}).get("free_memory_mib")
                schedulable_remaining = int(device["schedulable_memory_mib"]) - int(current["reserved_memory_mib"])
                if observed_free is None:
                    allocation_conflict = True
                    blockers.append(f"{device_id} has no fresh free-memory measurement")
                    break
                # A verified matching warm runtime already owns some of the
                # observed used VRAM. Do not require that same reservation a
                # second time when admitting work to it.
                resident_credit = int(predicted["vram_per_device_mib"]) if warm_resident else 0
                effective_free = min(schedulable_remaining, int(observed_free) + resident_credit)
                capacity.append(effective_free)
                observed_label = "unknown" if observed_free is None else f"{int(observed_free)} MiB"
                capacity_details.append(
                    f"{device_id} policy permits {schedulable_remaining} MiB, "
                    f"telemetry reports {observed_label} free, effective capacity {effective_free} MiB"
                )
            if allocation_conflict:
                continue
            per_device = int(predicted["vram_per_device_mib"])
            if any(free < per_device for free in capacity) and not drainable:
                blockers.append(
                    f"{','.join(candidate_ids)} requires {per_device} MiB VRAM per device; "
                    + "; ".join(capacity_details)
                )
                continue
            warm_bonus = 1000 if matching_runtime and matching_runtime.get("observed_state") == "ready" else 0
            free_bonus = sum(capacity) / 1000
            displacement_cost = len(drainable) * 100
            score = warm_bonus + free_bonus - displacement_cost
            candidates.append(
                {
                    "devices": [
                        {
                            "device_id": device_id,
                            "reserved_memory_mib": per_device,
                            "exclusive_use": bool(predicted["exclusive_gpu"]),
                        }
                        for device_id in candidate_ids
                    ],
                    "candidate_ids": candidate_ids,
                    "matching_runtime": matching_runtime,
                    "drainable": drainable,
                    "score": score,
                    "capacity": capacity,
                }
            )
        if not candidates:
            reason = " | ".join(dict.fromkeys(blockers)) if blockers else "No device set currently satisfies this request"
            return self._decision("WAITING", "WAITING_FOR_CAPACITY", reason)
        choice = max(candidates, key=lambda row: (row["score"], row["devices"][0]["device_id"]))
        if not prepare:
            instance = choice["matching_runtime"]
            endpoint = instance.get("endpoint") if instance else None
        else:
            if choice["drainable"]:
                if not self._drain_conflicts(choice["drainable"]):
                    names = ",".join(row["runtime_id"] for row in choice["drainable"])
                    return self._decision(
                        "WAITING",
                        "DRAIN_FAILED",
                        f"Selected placement must drain idle runtimes, but drain verification failed: {names}",
                    )
                return self._decision(
                    "DRAINING",
                    "DRAINING_IDLE_RUNTIMES",
                    f"Drained conflicting runtimes on {','.join(choice['candidate_ids'])}; waiting for telemetry verification",
                )
            instance, probe = self.lifecycle.prepare(workload, choice["candidate_ids"], request["shape"])
            if not probe.ready:
                return self._decision(
                    "WAITING",
                    "RUNTIME_NOT_READY",
                    probe.detail or "Selected runtime is not ready",
                )
            endpoint = probe.endpoint
        return {
            **self._decision("READY", "PLACEMENT_READY", "A compatible runtime and device set are ready"),
            "profile_id": profile.get("profile_id") if profile else None,
            "predicted": predicted,
            "devices": choice["devices"],
            "runtime_instance_id": instance["runtime_id"] if instance else None,
            "endpoint": endpoint,
            "score": choice["score"],
            "explanation": {
                "profile_confidence": predicted["confidence"],
                "candidate_count": len(candidates),
                "selected_devices": [row["device_id"] for row in choice["devices"]],
                "effective_free_mib": choice["capacity"],
                "warm_runtime_preferred": choice["score"] >= 1000,
            },
        }

    @staticmethod
    def _measurement_schedulable(measurement: dict[str, Any]) -> bool:
        if not measurement or measurement.get("free_memory_mib") is None:
            return False
        explicit = measurement.get("schedulable")
        if explicit is not None:
            return bool(explicit)
        health = str(measurement.get("health_state") or "").strip().lower()
        if health and health != "healthy":
            return False
        return str(measurement.get("telemetry_confidence") or "").lower() == "verified"

    def _runtime_conflicts(
        self,
        device_ids: list[str],
        desired_definition_id: str,
        desired_runtime_id: str | None = None,
    ) -> list[dict[str, Any]]:
        conflicts = []
        for runtime in self.store.list_runtimes():
            if not set(device_ids).intersection(runtime["devices"]):
                continue
            if desired_runtime_id and runtime["runtime_id"] == desired_runtime_id:
                continue
            if runtime["observed_state"] not in {"ready", "loading", "starting", "draining", "idle", "unknown"}:
                continue
            if runtime["observed_state"] == "idle" and not runtime.get("model_identity"):
                continue
            activity = ACTIVITY.snapshot(runtime.get("endpoint") or "")
            runtime["in_flight"] = max(int(runtime.get("in_flight") or 0), int(activity.get("in_flight") or 0))
            runtime["accepting_work"] = bool(activity.get("accepting", runtime.get("accepting_work")))
            conflicts.append(runtime)
        return conflicts

    def _drain_conflicts(self, conflicts: list[dict[str, Any]]) -> bool:
        if not self.is_enabled() or not bool(self.registry.policy.get("automatic_lifecycle_enabled")):
            return False
        for runtime in conflicts:
            if not self.lifecycle.begin_drain(runtime):
                return False
        for runtime in conflicts:
            result = self.lifecycle.unload(runtime)
            if not result.ready:
                return False
        self.telemetry.snapshot(force=True)
        return True

    def _queue_sort_key(self, request: dict[str, Any]) -> tuple[float, str]:
        """Priority with bounded aging; lower tuple values are scheduled first."""
        interval = max(1, int(self.registry.policy.get("aging_interval_seconds") or 300))
        maximum = max(0, int(self.registry.policy.get("aging_max_bonus") or 300))
        try:
            created = datetime.fromisoformat(str(request["created_at"]).replace("Z", "+00:00"))
            age_seconds = max(0.0, (datetime.now(timezone.utc) - created).total_seconds())
        except (TypeError, ValueError):
            age_seconds = 0.0
        bonus = min(maximum, int(age_seconds // interval))
        effective = int(request.get("priority_value") or 0) + bonus
        return (-float(effective), str(request.get("created_at") or ""))

    @staticmethod
    def _predicted_envelope(profile: dict[str, Any] | None, workload: dict[str, Any], device_count: int) -> dict[str, Any]:
        if profile:
            margin = max(0.0, float(profile["safety_margin"]))
            vram_peak = int(round(int(profile["vram_peak_mib"]) * (1 + margin)))
            ram_peak = int(round(int(profile["ram_peak_mib"]) * (1 + margin)))
            per_device = int((vram_peak + max(1, device_count) - 1) / max(1, device_count)) if device_count else 0
            return {
                "confidence": profile["confidence"],
                "vram_peak_mib": vram_peak,
                "vram_per_device_mib": per_device,
                "ram_peak_mib": ram_peak,
                "swap_peak_mib": int(profile["swap_peak_mib"]),
                "exclusive_gpu": bool(profile["exclusive_gpu"]),
                "safety_margin": margin,
            }
        placement = workload["placement"]
        minimum_ram = int(placement.get("minimum_available_ram_mib") or 0)
        return {
            "confidence": "conservative",
            "vram_peak_mib": 23040 * device_count,
            "vram_per_device_mib": 23040 if device_count else 0,
            "ram_peak_mib": minimum_ram,
            "swap_peak_mib": 0,
            "exclusive_gpu": True if device_count else False,
            "safety_margin": 0.0,
        }

    @staticmethod
    def _decision(state: str, reason_code: str, reason_message: str) -> dict[str, Any]:
        return {"state": state, "reason_code": reason_code, "reason_message": reason_message}

    def heartbeat(self, request_id: str, payload: HeartbeatRequest) -> dict[str, Any]:
        result = self.store.heartbeat(
            request_id,
            payload.fencing_token,
            int(self.registry.policy["lease_ttl_seconds"]),
            payload.progress,
        )
        self._sample_observations(request_id=request_id)
        return result

    def resume(self, request_id: str, payload: LeaseAction) -> dict[str, Any]:
        return self.store.resume_quarantined(
            request_id,
            payload.fencing_token,
            int(self.registry.policy["lease_ttl_seconds"]),
            int(self.registry.policy.get("recovery_grace_seconds") or 0),
        )

    def reclaim_quarantined(self, request_id: str, payload: LeaseAction) -> dict[str, Any]:
        request = self.store.get_request(request_id)
        allocation = request.get("allocation") or {}
        runtime_id = str(allocation.get("runtime_instance_id") or "")
        if runtime_id and self.is_enabled():
            runtime = self.store.get_runtime(runtime_id)
            active, certain = self.lifecycle.active_work(runtime)
            if active:
                raise ResourceConflict("backend still reports active work; quarantine remains held")
            if not certain:
                raise ResourceConflict("backend idle state could not be verified; quarantine remains held")
            unloaded = self.lifecycle.unload(runtime)
            if not unloaded.ready:
                raise ResourceConflict(f"runtime unload could not be verified: {unloaded.detail}")
        return self.store.reclaim_quarantined(request_id, payload.fencing_token, payload.details)

    def finish(self, request_id: str, payload: LeaseAction, outcome: str) -> dict[str, Any]:
        self._sample_observations(request_id=request_id)
        before = self.store.mark_releasing(request_id, payload.fencing_token)
        self._prepare_release(before)
        result = self.store.release(request_id, payload.fencing_token, outcome, payload.details)
        self._finish_observation(before, outcome)
        return result

    def _prepare_release(self, request: dict[str, Any]) -> None:
        if not self.is_enabled():
            return
        allocation = request.get("allocation") or {}
        workload = self.registry.workload(request["workload"]["id"], request["workload"]["revision"])
        if int(workload.get("warm_ttl_seconds") or 0) > 0:
            return
        runtime_id = str(allocation.get("runtime_instance_id") or "")
        if not runtime_id:
            return
        runtime = self.store.get_runtime(runtime_id)
        active, certain = self.lifecycle.active_work(runtime)
        if active:
            raise ResourceConflict("backend still reports active work; allocation remains held")
        if not certain:
            raise ResourceConflict("backend idle state could not be verified; allocation remains held")
        unloaded = self.lifecycle.unload(runtime)
        if not unloaded.ready:
            raise ResourceConflict(f"runtime unload could not be verified: {unloaded.detail}")
        predicted = allocation.get("predicted") or {}
        required_free = int(predicted.get("vram_per_device_mib") or 0)
        if not required_free or not allocation.get("devices"):
            return
        deadline = time.monotonic() + max(3.0, float(self.store.get_profile(allocation["profile_id"])["release_seconds"] or 0) + 10)
        while time.monotonic() < deadline:
            sample = self.telemetry.snapshot(force=True)
            if sample.get("confidence") != "verified":
                # Backend-native unload verification is the conservative
                # fallback when WSL GPU telemetry has opened its circuit.
                return
            observed = {str(row["device_id"]): row for row in sample.get("devices", [])}
            if all(int(observed.get(device_id, {}).get("free_memory_mib") or 0) >= required_free for device_id in allocation["devices"]):
                return
            time.sleep(1)
        raise ResourceConflict("runtime unloaded but expected VRAM release was not observed; allocation remains held")

    def _begin_observation(self, request: dict[str, Any]) -> None:
        allocation = request.get("allocation") or {}
        if not allocation.get("allocation_id"):
            return
        sample = self.telemetry.snapshot()
        with self._observation_lock:
            self._observations[str(allocation["allocation_id"])] = {
                "request_id": request["request_id"],
                "profile_id": allocation.get("profile_id"),
                "devices": list(allocation.get("devices") or []),
                "started_monotonic": time.monotonic(),
                "baseline": self._sample_values(sample, allocation.get("devices") or []),
                "peak": self._sample_values(sample, allocation.get("devices") or []),
                "confidence": sample.get("confidence") or "partial",
            }

    def _sample_observations(self, request_id: str | None = None) -> None:
        with self._observation_lock:
            targets = [
                (allocation_id, row)
                for allocation_id, row in self._observations.items()
                if request_id is None or row["request_id"] == request_id
            ]
        if not targets:
            return
        sample = self.telemetry.snapshot()
        with self._observation_lock:
            for allocation_id, row in targets:
                current = self._sample_values(sample, row["devices"])
                peak = row["peak"]
                peak["vram_mib"] = max(int(peak.get("vram_mib") or 0), int(current.get("vram_mib") or 0))
                peak["ram_mib"] = max(int(peak.get("ram_mib") or 0), int(current.get("ram_mib") or 0))
                row["confidence"] = self._minimum_confidence(str(row["confidence"]), str(sample.get("confidence") or "partial"))
                self._observations[allocation_id] = row

    def _finish_observation(self, request: dict[str, Any], outcome: str) -> None:
        allocation = request.get("allocation") or {}
        allocation_id = str(allocation.get("allocation_id") or "")
        with self._observation_lock:
            observation = self._observations.pop(allocation_id, None)
        if not observation or not observation.get("profile_id"):
            return
        baseline = observation["baseline"]
        peak = observation["peak"]
        vram_delta = max(0, int(peak.get("vram_mib") or 0) - int(baseline.get("vram_mib") or 0))
        ram_delta = max(0, int(peak.get("ram_mib") or 0) - int(baseline.get("ram_mib") or 0))
        measurement = MeasurementCreate(
            source="production",
            shape=request["shape"],
            baseline=baseline,
            peak={"vram_mib": vram_delta, "ram_mib": ram_delta},
            release=self._sample_values(self.telemetry.snapshot(), observation["devices"]),
            latency_seconds=max(0.0, time.monotonic() - float(observation["started_monotonic"])),
            outcome="success" if outcome == "completed" else ("canceled" if outcome == "canceled" else "failed"),
            telemetry_confidence=(
                observation["confidence"] if observation["confidence"] in {"verified", "partial", "stale", "conflict"} else "partial"
            ),
        )
        self.store.add_measurement(str(observation["profile_id"]), measurement.model_dump())

    @staticmethod
    def _sample_values(sample: dict[str, Any], devices: list[str]) -> dict[str, int]:
        selected = [row for row in sample.get("devices", []) if row.get("device_id") in set(devices)]
        host = sample.get("host_memory") or {}
        return {
            "vram_mib": sum(int(row.get("used_memory_mib") or 0) for row in selected),
            "ram_mib": int(host.get("used_mib") or 0),
            "swap_mib": int(host.get("swap_used_mib") or 0),
        }

    @staticmethod
    def _minimum_confidence(left: str, right: str) -> str:
        rank = {"verified": 3, "partial": 2, "stale": 1, "conflict": 0}
        return left if rank.get(left, 0) <= rank.get(right, 0) else right

    def cancel(self, request_id: str, actor: str = "client") -> dict[str, Any]:
        return self.store.cancel(request_id, actor)

    def upsert_profile(self, payload: ProfileUpsert) -> dict[str, Any]:
        workload = self.registry.workload(payload.workload.id, payload.workload.revision)
        self.registry.validate_shape(workload, payload.shape)
        if payload.runtime_id != workload["runtime_id"]:
            raise RegistryError("profile runtime_id does not match its workload definition")
        return self.store.upsert_profile(payload)

    def add_measurement(self, profile_id: str, payload: MeasurementCreate) -> dict[str, Any]:
        return self.store.add_measurement(profile_id, payload.model_dump())

    def register_runtime(self, payload: RuntimeRegistration) -> dict[str, Any]:
        definition = self.registry.runtime(payload.definition_id)
        if payload.definition_revision != int(definition["revision"]):
            raise RegistryError("runtime definition revision mismatch")
        if len(payload.devices) not in {int(value) for value in definition["supported_device_counts"]}:
            raise RegistryError("runtime device count is unsupported")
        known_devices = {row["id"] for row in self.registry.devices()}
        if not set(payload.devices).issubset(known_devices):
            raise RegistryError("runtime references an unknown device")
        if payload.unit_name and payload.unit_name not in set(definition.get("unit_allowlist", [])):
            raise RegistryError("runtime references a non-allowlisted systemd unit")
        if payload.endpoint:
            self.lifecycle.probe(definition, payload.endpoint)  # Also validates loopback endpoint boundaries.
        return self.store.upsert_runtime(payload)

    def runtime_pin(self, runtime_id: str, pinned: bool) -> dict[str, Any]:
        with self._schedule_lock:
            return self.store.update_runtime(runtime_id, pinned=pinned)

    def summary(self) -> dict[str, Any]:
        pending = self.store.list_requests(states=["SUBMITTED", "PLANNING", "WAITING", "DRAINING", "PREPARING"])
        active = self.store.list_allocations(active_only=True)
        control = self.control_status()
        return {
            "ok": True,
            "schema_version": self.store.runtime_store.schema_version(),
            "registry_schema_version": self.registry.document["schema_version"],
            **control,
            # Compatibility field now reflects effective automation, not only
            # the static registry policy.
            "automatic_lifecycle_enabled": control["effective_automatic_lifecycle_enabled"],
            "pending_requests": len(pending),
            "active_allocations": len(active),
            "quarantined_allocations": sum(1 for row in active if row["state"] == "QUARANTINED"),
            "telemetry": self.telemetry.snapshot(),
        }
