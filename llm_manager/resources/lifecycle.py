from __future__ import annotations

import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit

import requests

from .activity import ACTIVITY
from .registry import WorkloadRegistry
from .store import ResourceStore


class LifecycleError(RuntimeError):
    pass


def _loopback_endpoint(endpoint: str) -> str:
    parsed = urlsplit(str(endpoint or "").strip())
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise LifecycleError("managed runtime endpoints must use loopback HTTP")
    if parsed.username or parsed.password or not parsed.port:
        raise LifecycleError("managed runtime endpoint must have an explicit port and no credentials")
    return endpoint.rstrip("/")


@dataclass
class RuntimeProbe:
    ready: bool
    endpoint: str | None
    identity: str | None
    detail: str | None
    payload: dict[str, Any] | None = None
    uncertain: bool = False


@dataclass
class SystemdState:
    active: bool
    main_pid: int
    active_state: str
    sub_state: str
    detail: str | None = None


class LifecycleManager:
    def __init__(
        self,
        registry: WorkloadRegistry,
        store: ResourceStore,
        *,
        http: Any = requests,
        mutation_allowed: Callable[[], bool] | None = None,
    ):
        self.registry = registry
        self.store = store
        self.http = http
        self._mutation_allowed = mutation_allowed or (lambda: True)

    def _disabled_probe(self, runtime: dict[str, Any] | None = None) -> RuntimeProbe:
        row = runtime or {}
        return RuntimeProbe(
            False,
            str(row.get("endpoint") or "") or None,
            row.get("model_identity"),
            "resource manager is disabled; lifecycle mutation was not attempted",
        )

    def resolve_instance(
        self,
        runtime_definition: dict[str, Any],
        devices: list[str],
        eligible_instance_ids: list[str] | None = None,
    ) -> dict[str, Any] | None:
        allowed = set(eligible_instance_ids or [])
        for row in self.store.list_runtimes():
            if allowed and row["runtime_id"] not in allowed:
                continue
            if row["definition_id"] == runtime_definition["id"] and row["devices"] == devices:
                return row
        return None

    def probe(self, runtime_definition: dict[str, Any], endpoint: str | None) -> RuntimeProbe:
        if not endpoint:
            return RuntimeProbe(False, None, None, "runtime has no endpoint")
        endpoint = _loopback_endpoint(endpoint)
        path = str(runtime_definition.get("readiness_path") or "").strip()
        if not path:
            return RuntimeProbe(False, endpoint, None, "runtime has no readiness adapter")
        try:
            response = self.http.get(urljoin(endpoint + "/", path.lstrip("/")), timeout=3)
            response.raise_for_status()
            payload = response.json()
        except requests.ConnectionError as exc:
            return RuntimeProbe(False, endpoint, None, str(exc), uncertain=False)
        except requests.Timeout as exc:
            return RuntimeProbe(False, endpoint, None, str(exc), uncertain=True)
        except Exception as exc:
            return RuntimeProbe(False, endpoint, None, str(exc), uncertain=True)
        identity = self._identity(runtime_definition, payload)
        return RuntimeProbe(True, endpoint, identity, None, payload if isinstance(payload, dict) else None)

    def probe_instance(self, runtime_definition: dict[str, Any], instance: dict[str, Any]) -> RuntimeProbe:
        """Probe readiness only when the configured unit can own the endpoint.

        Loopback ports are shared host state. Without this check, a legacy or
        duplicate unit on the same port can make a stopped instance look ready.
        """
        endpoint = instance.get("endpoint")
        unit = str(instance.get("unit_name") or "").strip()
        if runtime_definition.get("lifecycle") == "systemd" and unit:
            state = self._systemd_state(unit)
            if not state.active:
                detail = state.detail or f"{unit} is {state.active_state}/{state.sub_state}"
                uncertain = state.active_state not in {"inactive", "failed"}
                return RuntimeProbe(False, endpoint, None, detail, uncertain=uncertain)
        return self.probe(runtime_definition, endpoint)

    def prepare(
        self,
        workload: dict[str, Any],
        devices: list[str],
        shape: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, RuntimeProbe]:
        definition = self.registry.runtime(str(workload["runtime_id"]))
        instance = self.resolve_instance(definition, devices, workload.get("placement", {}).get("runtime_instances"))
        if instance is None:
            return None, RuntimeProbe(False, None, None, "no concrete runtime instance is registered for this device set")
        endpoint = instance.get("endpoint")
        probe = self.probe_instance(definition, instance)
        expected_model = str(shape.get("model") or "").strip()
        if probe.ready and workload.get("kind") == "llm" and expected_model and probe.identity != expected_model:
            probe = RuntimeProbe(
                False,
                probe.endpoint,
                probe.identity,
                f"runtime serves {probe.identity or 'an unknown model'}, not requested model {expected_model}",
                probe.payload,
            )
        if probe.ready:
            runtime_id = instance["runtime_id"]
            instance = self.store.upsert_runtime(
                {
                    "runtime_id": runtime_id,
                    "definition_id": definition["id"],
                    "definition_revision": definition["revision"],
                    "devices": devices,
                    "model_identity": probe.identity or str(shape.get("model") or shape.get("profile_id") or ""),
                    "endpoint": probe.endpoint,
                    "unit_name": instance.get("unit_name"),
                    "observed_state": "ready",
                    # Readiness is observed state, not operator intent. An
                    # on-demand runtime must remain on-demand after a request
                    # or the background restorer will resurrect it after a
                    # different workload legitimately drains it.
                    "desired_state": instance.get("desired_state") or "on-demand",
                    "accepting_work": True,
                    "pinned": bool(instance.get("pinned")),
                    "preemptible": bool(instance.get("preemptible")),
                    "configuration_fingerprint": instance.get("configuration_fingerprint"),
                }
            )
            ACTIVITY.set_accepting(probe.endpoint or "", True)
            return instance, probe
        automatic = bool(self.registry.policy.get("automatic_lifecycle_enabled")) and bool(
            definition.get("automatic_lifecycle")
        )
        if not automatic:
            return instance, probe
        if not self._mutation_allowed():
            return instance, self._disabled_probe(instance)
        if definition.get("lifecycle") != "systemd":
            return instance, RuntimeProbe(False, endpoint, None, "runtime is not startable by an allowlisted adapter")
        unit = instance.get("unit_name")
        if not unit:
            return instance, RuntimeProbe(False, endpoint, None, "no concrete allowlisted systemd unit is registered")
        try:
            self._systemctl(definition, unit, "start")
        except LifecycleError as exc:
            return instance, RuntimeProbe(False, endpoint, None, f"runtime start failed: {exc}")
        deadline = time.monotonic() + 90
        last = probe
        while time.monotonic() < deadline:
            last = self.probe_instance(definition, instance)
            if last.ready:
                return self.prepare(workload, devices, shape)
            time.sleep(1)
        return instance, RuntimeProbe(False, endpoint, None, last.detail or "runtime did not become ready")

    def begin_drain(self, runtime: dict[str, Any]) -> bool:
        if not self._mutation_allowed():
            return False
        if runtime.get("pinned") or not runtime.get("preemptible") or int(runtime.get("in_flight") or 0) > 0:
            return False
        endpoint = str(runtime.get("endpoint") or "")
        if endpoint:
            ACTIVITY.set_accepting(endpoint, False)
            activity = ACTIVITY.snapshot(endpoint)
            if int(activity.get("in_flight") or 0) > 0:
                return False
        active, certain = self.active_work(runtime)
        if active or not certain:
            return False
        self.store.update_runtime(runtime["runtime_id"], accepting_work=False, observed_state="draining")
        return True

    def active_work(self, runtime: dict[str, Any]) -> tuple[bool, bool]:
        """Return (active, certain). Uncertainty always prevents preemption."""
        definition = self.registry.runtime(str(runtime["definition_id"]))
        endpoint = str(runtime.get("endpoint") or "")
        activity = ACTIVITY.snapshot(endpoint)
        if int(activity.get("in_flight") or 0) > 0:
            return True, True
        unit = str(runtime.get("unit_name") or "").strip()
        if definition.get("lifecycle") == "systemd" and unit:
            state = self._systemd_state(unit)
            if not state.active and state.active_state in {"inactive", "failed"}:
                return False, True
        if not endpoint:
            return False, False
        try:
            endpoint = _loopback_endpoint(endpoint)
            if definition["backend_type"] == "comfy":
                response = self.http.get(urljoin(endpoint + "/", "queue"), timeout=3)
                response.raise_for_status()
                payload = response.json()
                active = bool((payload.get("queue_running") or []) or (payload.get("queue_pending") or []))
                return active, True
            if definition["backend_type"] == "a1111":
                response = self.http.get(urljoin(endpoint + "/", "sdapi/v1/progress"), timeout=3)
                response.raise_for_status()
                payload = response.json()
                state = payload.get("state") if isinstance(payload, dict) else {}
                active = bool(float(payload.get("progress") or 0) > 0 or int((state or {}).get("job_count") or 0) > 0)
                return active, True
            if definition["backend_type"] == "wan-diffusers":
                response = self.http.get(urljoin(endpoint + "/", "active"), timeout=3)
                response.raise_for_status()
                payload = response.json()
                return bool(int(payload.get("active") or 0)), True
            if definition["backend_type"] in {"openai-compatible", "tgw"}:
                # All canonical llm-manager requests are tracked in-process.
                # Standalone direct consumers are an operator-controlled risk.
                return False, True
        except Exception:
            return False, False
        return False, False

    def unload(self, runtime: dict[str, Any]) -> RuntimeProbe:
        if not self._mutation_allowed():
            return self._disabled_probe(runtime)
        definition = self.registry.runtime(str(runtime["definition_id"]))
        endpoint = str(runtime.get("endpoint") or "")
        unload_path = str(definition.get("unload_path") or "").strip()
        if unload_path and endpoint:
            endpoint = _loopback_endpoint(endpoint)
            body = {"unload_models": True, "free_memory": True} if definition["backend_type"] == "comfy" else {}
            try:
                response = self.http.post(urljoin(endpoint + "/", unload_path.lstrip("/")), json=body, timeout=10)
                response.raise_for_status()
            except Exception as exc:
                return RuntimeProbe(False, endpoint, runtime.get("model_identity"), str(exc))
            if bool(definition.get("stop_after_unload")) and runtime.get("unit_name"):
                settle_seconds = max(0.0, min(60.0, float(definition.get("unload_settle_seconds") or 0)))
                if settle_seconds:
                    # ComfyUI acknowledges /free before its prompt worker has
                    # necessarily finished detaching model patches. Give that
                    # worker a bounded grace period before systemd signals the
                    # process, avoiding shutdown races and core dumps.
                    time.sleep(settle_seconds)
                try:
                    self._systemctl(definition, str(runtime["unit_name"]), "stop")
                except LifecycleError as exc:
                    return RuntimeProbe(False, endpoint, runtime.get("model_identity"), f"runtime stop failed: {exc}")
                stopped = self._wait_systemd_inactive(str(runtime["unit_name"]), timeout_seconds=30)
                if not stopped:
                    return RuntimeProbe(False, endpoint, runtime.get("model_identity"), "runtime unit did not stop")
                self.store.update_runtime(
                    runtime["runtime_id"], observed_state="stopped", accepting_work=False, model_identity=None
                )
            else:
                self.store.update_runtime(runtime["runtime_id"], observed_state="idle", model_identity=None)
            return RuntimeProbe(True, endpoint, None, None)
        automatic = bool(self.registry.policy.get("automatic_lifecycle_enabled")) and bool(
            definition.get("automatic_lifecycle")
        )
        if automatic and definition.get("lifecycle") == "systemd" and runtime.get("unit_name"):
            try:
                self._systemctl(definition, str(runtime["unit_name"]), "stop")
            except LifecycleError as exc:
                return RuntimeProbe(False, endpoint or None, runtime.get("model_identity"), f"runtime stop failed: {exc}")
            if not self._wait_systemd_inactive(str(runtime["unit_name"]), timeout_seconds=30):
                return RuntimeProbe(False, endpoint or None, runtime.get("model_identity"), "runtime unit did not stop")
            self.store.update_runtime(runtime["runtime_id"], observed_state="stopped", accepting_work=False, model_identity=None)
            return RuntimeProbe(True, endpoint or None, None, None)
        return RuntimeProbe(False, endpoint or None, runtime.get("model_identity"), "no enabled unload/stop adapter")

    def restore(self, runtime: dict[str, Any]) -> RuntimeProbe:
        if not self._mutation_allowed():
            return self._disabled_probe(runtime)
        definition = self.registry.runtime(str(runtime["definition_id"]))
        endpoint = str(runtime.get("endpoint") or "")
        current = self.probe_instance(definition, runtime)
        if current.ready:
            self.store.update_runtime(runtime["runtime_id"], observed_state="ready", accepting_work=True)
            ACTIVITY.set_accepting(endpoint, True)
            return current
        automatic = bool(self.registry.policy.get("automatic_lifecycle_enabled")) and bool(
            definition.get("automatic_lifecycle")
        )
        if not automatic or definition.get("lifecycle") != "systemd" or not runtime.get("unit_name"):
            return RuntimeProbe(False, endpoint or None, None, "automatic restoration is disabled")
        try:
            self._systemctl(definition, str(runtime["unit_name"]), "start")
        except LifecycleError as exc:
            self.store.update_runtime(runtime["runtime_id"], observed_state="failed", accepting_work=False)
            return RuntimeProbe(False, endpoint or None, None, f"runtime start failed: {exc}")
        deadline = time.monotonic() + 120
        last = current
        while time.monotonic() < deadline:
            last = self.probe_instance(definition, runtime)
            if last.ready:
                self.store.update_runtime(runtime["runtime_id"], observed_state="ready", accepting_work=True)
                ACTIVITY.set_accepting(endpoint, True)
                return last
            time.sleep(1)
        self.store.update_runtime(runtime["runtime_id"], observed_state="failed", accepting_work=False)
        return RuntimeProbe(False, endpoint or None, None, last.detail or "runtime restoration timed out")

    @staticmethod
    def _identity(definition: dict[str, Any], payload: Any) -> str | None:
        if not isinstance(payload, dict):
            return None
        if definition["backend_type"] in {"openai-compatible", "tgw"}:
            rows = payload.get("data")
            if isinstance(rows, list) and rows and isinstance(rows[0], dict):
                return str(rows[0].get("id") or "") or None
        if definition["backend_type"] == "a1111":
            return str(payload.get("sd_model_checkpoint") or "") or None
        if definition["backend_type"] == "comfy":
            return "comfy-runtime"
        if definition["backend_type"] == "wan-diffusers":
            return (str(payload.get("model") or "") or None) if payload.get("loaded") else None
        return None

    @staticmethod
    def _systemd_state(unit: str) -> SystemdState:
        try:
            result = subprocess.run(
                [
                    "systemctl",
                    "show",
                    unit,
                    "--property=ActiveState,SubState,MainPID",
                ],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except Exception as exc:
            return SystemdState(False, 0, "unknown", "unknown", str(exc))
        values = {}
        for line in (result.stdout or "").splitlines():
            key, separator, value = line.partition("=")
            if separator:
                values[key.strip()] = value.strip()
        active_state = values.get("ActiveState", "unknown")
        sub_state = values.get("SubState", "unknown")
        try:
            main_pid = int(values.get("MainPID", "0"))
        except ValueError:
            main_pid = 0
        detail = None
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "systemctl show failed").strip()[-500:]
        return SystemdState(
            bool(result.returncode == 0 and active_state == "active" and main_pid > 0),
            main_pid,
            active_state,
            sub_state,
            detail,
        )

    @classmethod
    def _wait_systemd_inactive(cls, unit: str, *, timeout_seconds: float) -> bool:
        deadline = time.monotonic() + max(0.1, timeout_seconds)
        while time.monotonic() < deadline:
            state = cls._systemd_state(unit)
            if not state.active and state.active_state in {"inactive", "failed"}:
                return True
            time.sleep(0.25)
        return False

    @staticmethod
    def _systemctl(definition: dict[str, Any], unit: str, action: str) -> None:
        if action not in {"start", "stop", "restart"}:
            raise LifecycleError("unsupported systemd action")
        allowlist = {str(row) for row in definition.get("unit_allowlist", [])}
        if unit not in allowlist:
            raise LifecycleError(f"systemd unit is not allowlisted for runtime {definition['id']}")
        try:
            result = subprocess.run(
                ["sudo", "-n", "systemctl", action, unit],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except Exception as exc:
            raise LifecycleError(str(exc)) from exc
        if result.returncode != 0:
            raise LifecycleError((result.stderr or result.stdout or f"systemctl {action} failed").strip()[-1000:])
