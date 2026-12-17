from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

try:
    from ..runtime_store import SQLiteRuntimeStore
except ImportError:  # Support direct execution via llm_manager/server.py.
    from runtime_store import SQLiteRuntimeStore
from .registry import WorkloadRegistry, shape_key
from .schemas import ACTIVE_ALLOCATION_STATES, ProfileUpsert, ResourceRequestCreate, RuntimeRegistration


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def utc_after(seconds: int | float) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=float(seconds))).isoformat().replace("+00:00", "Z")


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _loads(value: str | None, default: Any) -> Any:
    try:
        return json.loads(value or "")
    except (TypeError, json.JSONDecodeError):
        return default


class ResourceConflict(RuntimeError):
    pass


class ResourceNotFound(KeyError):
    pass


class ResourceStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.runtime_store = SQLiteRuntimeStore(self.path)
        self.runtime_store.schema_version()

    def connect(self):
        return self.runtime_store.connect()

    def get_control(self) -> dict[str, Any]:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT manager_enabled,version,changed_at,changed_by,reason "
                "FROM resource_control WHERE control_id=1"
            ).fetchone()
        if row is None:
            raise RuntimeError("resource control row is missing")
        return {
            "manager_enabled": bool(row["manager_enabled"]),
            "version": int(row["version"]),
            "changed_at": str(row["changed_at"]),
            "changed_by": str(row["changed_by"]),
            "reason": str(row["reason"]),
        }

    def update_control(
        self,
        enabled: bool,
        *,
        expected_version: int | None,
        actor: str,
        reason: str,
    ) -> dict[str, Any]:
        actor_text = str(actor or "operator").strip()[:120] or "operator"
        reason_text = str(reason or "Operator changed resource manager state").strip()[:500]
        now = utc_now()
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT manager_enabled,version,changed_at,changed_by,reason "
                    "FROM resource_control WHERE control_id=1"
                ).fetchone()
                if row is None:
                    raise RuntimeError("resource control row is missing")
                current_version = int(row["version"])
                current_enabled = bool(row["manager_enabled"])
                if expected_version is not None and int(expected_version) != current_version:
                    raise ResourceConflict(
                        f"resource control version changed; expected {expected_version}, current {current_version}"
                    )
                if current_enabled == bool(enabled):
                    connection.rollback()
                    return {
                        "manager_enabled": current_enabled,
                        "version": current_version,
                        "changed_at": str(row["changed_at"]),
                        "changed_by": str(row["changed_by"]),
                        "reason": str(row["reason"]),
                    }
                next_version = current_version + 1
                connection.execute(
                    "UPDATE resource_control SET manager_enabled=?,version=?,changed_at=?,changed_by=?,reason=? "
                    "WHERE control_id=1",
                    (int(bool(enabled)), next_version, now, actor_text, reason_text),
                )
                self._event(
                    connection,
                    event_type="resource_manager.enabled" if enabled else "resource_manager.disabled",
                    actor=actor_text,
                    before="enabled" if current_enabled else "disabled",
                    after="enabled" if enabled else "disabled",
                    reason="OPERATOR_CONTROL_CHANGE",
                    details={"reason": reason_text, "control_version": next_version},
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return self.get_control()

    def sync_registry(self, registry: WorkloadRegistry) -> None:
        now = utc_now()
        configured_ids: set[str] = set()
        with self.connect() as connection, connection:
            for row in registry.devices():
                device_id = str(row["id"])
                configured_ids.add(device_id)
                total = int(row.get("total_memory_mib") or 0)
                reserve = int(row.get("safety_reserve_mib") or 0)
                connection.execute(
                    "INSERT INTO resource_devices(device_id,host_id,kind,physical_index,uuid,name,total_memory_mib,"
                    "schedulable_memory_mib,capabilities_json,administrative_state,health_state,created_at,updated_at) "
                    "VALUES (?, 'local', ?, ?, ?, ?, ?, ?, ?, 'online', 'unknown', ?, ?) "
                    "ON CONFLICT(device_id) DO UPDATE SET kind=excluded.kind,physical_index=excluded.physical_index,"
                    "uuid=COALESCE(excluded.uuid,resource_devices.uuid),name=excluded.name,total_memory_mib=excluded.total_memory_mib,"
                    "schedulable_memory_mib=excluded.schedulable_memory_mib,capabilities_json=excluded.capabilities_json,"
                    "updated_at=excluded.updated_at",
                    (
                        device_id,
                        str(row["kind"]),
                        row.get("physical_index"),
                        row.get("uuid"),
                        str(row["name"]),
                        total,
                        max(0, total - reserve),
                        _json(row.get("capabilities") or {}),
                        now,
                        now,
                    ),
                )
            existing = connection.execute("SELECT device_id FROM resource_devices").fetchall()
            for row in existing:
                if str(row["device_id"]) not in configured_ids:
                    connection.execute(
                        "UPDATE resource_devices SET administrative_state='offline',updated_at=? WHERE device_id=?",
                        (now, str(row["device_id"])),
                    )

    def list_devices(self) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute("SELECT * FROM resource_devices ORDER BY kind,physical_index,device_id").fetchall()
        return [self._device(row) for row in rows]

    def set_device_state(self, device_id: str, state: str) -> dict[str, Any]:
        now = utc_now()
        with self.connect() as connection, connection:
            result = connection.execute(
                "UPDATE resource_devices SET administrative_state=?,updated_at=? WHERE device_id=?",
                (state, now, device_id),
            )
            if result.rowcount != 1:
                raise ResourceNotFound(device_id)
        return next(row for row in self.list_devices() if row["device_id"] == device_id)

    def update_device_health(self, device_id: str, state: str, uuid_value: str | None = None) -> None:
        with self.connect() as connection, connection:
            connection.execute(
                "UPDATE resource_devices SET health_state=?,uuid=COALESCE(?,uuid),updated_at=? WHERE device_id=?",
                (state, uuid_value, utc_now(), device_id),
            )

    def upsert_runtime(self, registration: RuntimeRegistration | dict[str, Any]) -> dict[str, Any]:
        row = registration.model_dump() if isinstance(registration, RuntimeRegistration) else dict(registration)
        now = utc_now()
        with self.connect() as connection, connection:
            connection.execute(
                "INSERT INTO resource_runtime_instances(runtime_id,definition_id,definition_revision,device_set_json,"
                "model_identity,endpoint,unit_name,observed_state,desired_state,accepting_work,in_flight,pinned,"
                "preemptible,configuration_fingerprint,last_activity_at,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(runtime_id) DO UPDATE SET "
                "definition_id=excluded.definition_id,definition_revision=excluded.definition_revision,"
                "device_set_json=excluded.device_set_json,model_identity=excluded.model_identity,endpoint=excluded.endpoint,"
                "unit_name=excluded.unit_name,observed_state=excluded.observed_state,desired_state=excluded.desired_state,"
                "accepting_work=excluded.accepting_work,pinned=excluded.pinned,preemptible=excluded.preemptible,"
                "configuration_fingerprint=excluded.configuration_fingerprint,updated_at=excluded.updated_at",
                (
                    str(row["runtime_id"]),
                    str(row["definition_id"]),
                    int(row.get("definition_revision") or 1),
                    _json(row.get("devices") or []),
                    row.get("model_identity"),
                    row.get("endpoint"),
                    row.get("unit_name"),
                    str(row.get("observed_state") or "unknown"),
                    str(row.get("desired_state") or "stopped"),
                    int(bool(row.get("accepting_work"))),
                    int(row.get("in_flight") or 0),
                    int(bool(row.get("pinned"))),
                    int(bool(row.get("preemptible"))),
                    row.get("configuration_fingerprint"),
                    row.get("last_activity_at"),
                    now,
                    now,
                ),
            )
        return self.get_runtime(str(row["runtime_id"]))

    def update_runtime(self, runtime_id: str, **values: Any) -> dict[str, Any]:
        allowed = {
            "observed_state",
            "desired_state",
            "accepting_work",
            "in_flight",
            "pinned",
            "preemptible",
            "last_activity_at",
            "model_identity",
            "endpoint",
            "unit_name",
            "device_set_json",
        }
        assignments = []
        params: list[Any] = []
        for key, value in values.items():
            if key not in allowed:
                raise ValueError(f"unsupported runtime update field: {key}")
            assignments.append(f"{key}=?")
            if key in {"accepting_work", "pinned", "preemptible"}:
                value = int(bool(value))
            if key == "device_set_json" and not isinstance(value, str):
                value = _json(value)
            params.append(value)
        if not assignments:
            return self.get_runtime(runtime_id)
        assignments.append("updated_at=?")
        params.extend((utc_now(), runtime_id))
        with self.connect() as connection, connection:
            result = connection.execute(
                f"UPDATE resource_runtime_instances SET {','.join(assignments)} WHERE runtime_id=?",  # noqa: S608
                params,
            )
            if result.rowcount != 1:
                raise ResourceNotFound(runtime_id)
        return self.get_runtime(runtime_id)

    def get_runtime(self, runtime_id: str) -> dict[str, Any]:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM resource_runtime_instances WHERE runtime_id=?", (runtime_id,)
            ).fetchone()
        if row is None:
            raise ResourceNotFound(runtime_id)
        return self._runtime(row)

    def list_runtimes(self) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute("SELECT * FROM resource_runtime_instances ORDER BY runtime_id").fetchall()
        return [self._runtime(row) for row in rows]

    def upsert_profile(self, payload: ProfileUpsert) -> dict[str, Any]:
        values = payload.model_dump()
        key = shape_key(values["shape"])
        profile_id = values.get("profile_id") or "rp_" + hashlib.sha256(
            _json(
                {
                    "workload": values["workload"],
                    "runtime": values["runtime_id"],
                    "model": values["model_identity"],
                    "shape": values["shape"],
                    "device_count": values["device_count"],
                    "environment": values["environment_fingerprint"],
                }
            ).encode()
        ).hexdigest()[:24]
        now = utc_now()
        workload = values["workload"]
        with self.connect() as connection, connection:
            connection.execute(
                "INSERT INTO resource_profiles(profile_id,workload_id,workload_revision,runtime_id,model_identity,"
                "shape_key,shape_json,device_count,exclusive_gpu,vram_peak_mib,ram_peak_mib,swap_peak_mib,load_seconds,"
                "release_seconds,safety_margin,sample_count,confidence,environment_fingerprint,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(profile_id) DO UPDATE SET "
                "vram_peak_mib=excluded.vram_peak_mib,ram_peak_mib=excluded.ram_peak_mib,"
                "swap_peak_mib=excluded.swap_peak_mib,load_seconds=excluded.load_seconds,"
                "release_seconds=excluded.release_seconds,safety_margin=excluded.safety_margin,"
                "sample_count=excluded.sample_count,confidence=excluded.confidence,invalidated_at=NULL,updated_at=excluded.updated_at",
                (
                    profile_id,
                    workload["id"],
                    int(workload["revision"]),
                    values["runtime_id"],
                    values["model_identity"],
                    key,
                    _json(values["shape"]),
                    int(values["device_count"]),
                    int(values["exclusive_gpu"]),
                    int(values["vram_peak_mib"]),
                    int(values["ram_peak_mib"]),
                    int(values["swap_peak_mib"]),
                    float(values["load_seconds"]),
                    float(values["release_seconds"]),
                    float(values["safety_margin"]),
                    int(values["sample_count"]),
                    values["confidence"],
                    values["environment_fingerprint"],
                    now,
                    now,
                ),
            )
        return self.get_profile(profile_id)

    def get_profile(self, profile_id: str) -> dict[str, Any]:
        with self.connect() as connection:
            row = connection.execute("SELECT * FROM resource_profiles WHERE profile_id=?", (profile_id,)).fetchone()
        if row is None:
            raise ResourceNotFound(profile_id)
        return self._profile(row)

    def find_profile(
        self,
        workload_id: str,
        revision: int,
        runtime_id: str,
        model_identity: str,
        shape: dict[str, Any],
        device_count: int,
        environment_fingerprint: str = "",
    ) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM resource_profiles WHERE workload_id=? AND workload_revision=? AND runtime_id=? "
                "AND model_identity=? AND shape_key=? AND device_count=? AND environment_fingerprint=? "
                "AND invalidated_at IS NULL ORDER BY updated_at DESC LIMIT 1",
                (
                    workload_id,
                    revision,
                    runtime_id,
                    model_identity,
                    shape_key(shape),
                    device_count,
                    environment_fingerprint,
                ),
            ).fetchone()
        return self._profile(row) if row else None

    def list_profiles(self, workload_id: str | None = None) -> list[dict[str, Any]]:
        query = "SELECT * FROM resource_profiles"
        params: tuple[Any, ...] = ()
        if workload_id:
            query += " WHERE workload_id=?"
            params = (workload_id,)
        query += " ORDER BY workload_id,updated_at DESC"
        with self.connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [self._profile(row) for row in rows]

    def add_measurement(self, profile_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.get_profile(profile_id)
        measurement_id = "rm_" + uuid.uuid4().hex
        now = utc_now()
        with self.connect() as connection, connection:
            connection.execute(
                "INSERT INTO resource_profile_measurements(measurement_id,profile_id,source,shape_json,baseline_json,"
                "peak_json,steady_json,release_json,latency_seconds,throughput,outcome,error_category,"
                "telemetry_confidence,recorded_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    measurement_id,
                    profile_id,
                    payload["source"],
                    _json(payload.get("shape") or {}),
                    _json(payload.get("baseline") or {}),
                    _json(payload.get("peak") or {}),
                    _json(payload.get("steady") or {}),
                    _json(payload.get("release") or {}),
                    payload.get("latency_seconds"),
                    payload.get("throughput"),
                    payload["outcome"],
                    payload.get("error_category"),
                    payload.get("telemetry_confidence") or "partial",
                    now,
                ),
            )
            if payload["outcome"] == "oom":
                connection.execute(
                    "UPDATE resource_profiles SET confidence='unsafe',updated_at=? WHERE profile_id=?",
                    (now, profile_id),
                )
            elif payload["outcome"] == "success" and payload.get("telemetry_confidence") == "verified":
                peak = payload.get("peak") or {}
                observed_vram = int(peak.get("vram_mib") or 0)
                observed_ram = int(peak.get("ram_mib") or 0)
                connection.execute(
                    "UPDATE resource_profiles SET sample_count=sample_count+1,"
                    "vram_peak_mib=MAX(vram_peak_mib,?),ram_peak_mib=MAX(ram_peak_mib,?),updated_at=? WHERE profile_id=?",
                    (observed_vram, observed_ram, now, profile_id),
                )
        return self.get_measurement(measurement_id)

    def get_measurement(self, measurement_id: str) -> dict[str, Any]:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM resource_profile_measurements WHERE measurement_id=?", (measurement_id,)
            ).fetchone()
        if row is None:
            raise ResourceNotFound(measurement_id)
        return self._measurement(row)

    def list_measurements(self, profile_id: str, limit: int = 200) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM resource_profile_measurements WHERE profile_id=? ORDER BY recorded_at DESC LIMIT ?",
                (profile_id, max(1, min(2000, int(limit)))),
            ).fetchall()
        return [self._measurement(row) for row in rows]

    def promote_controlled_measurements(
        self,
        profile_id: str,
        *,
        minimum_samples: int = 3,
        safety_margin: float = 0.15,
    ) -> dict[str, Any]:
        self.get_profile(profile_id)
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM resource_profile_measurements WHERE profile_id=? AND source='controlled' "
                "AND outcome='success' AND telemetry_confidence='verified' ORDER BY recorded_at",
                (profile_id,),
            ).fetchall()
        samples = [self._measurement(row) for row in rows]
        if len(samples) < int(minimum_samples):
            raise ResourceConflict(
                f"profile requires at least {minimum_samples} verified controlled samples; found {len(samples)}"
            )

        def percentile95(key: str) -> int:
            values = sorted(int((sample.get("peak") or {}).get(key) or 0) for sample in samples)
            index = max(0, min(len(values) - 1, ((95 * len(values) + 99) // 100) - 1))
            return values[index]

        vram = percentile95("vram_mib")
        ram = percentile95("ram_mib")
        swap = percentile95("swap_mib")
        if vram <= 0:
            raise ResourceConflict("controlled samples do not contain a positive VRAM peak")
        now = utc_now()
        with self.connect() as connection, connection:
            connection.execute(
                "UPDATE resource_profiles SET vram_peak_mib=?,ram_peak_mib=?,swap_peak_mib=?,safety_margin=?,"
                "sample_count=?,confidence='measured',updated_at=? WHERE profile_id=?",
                (vram, ram, swap, float(safety_margin), len(samples), now, profile_id),
            )
        return self.get_profile(profile_id)

    def create_request(
        self,
        payload: ResourceRequestCreate,
        workload: dict[str, Any],
        normalized_shape: dict[str, Any],
        priority_class: str,
        priority_value: int,
    ) -> tuple[dict[str, Any], bool]:
        now = utc_now()
        request_id = "rq_" + uuid.uuid4().hex
        canonical = {
            "source_job": payload.source_job,
            "workload_id": workload["id"],
            "workload_revision": workload["revision"],
            "shape": normalized_shape,
            "priority_class": priority_class,
            "deadline_at": payload.deadline_at,
        }
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                existing = connection.execute(
                    "SELECT * FROM resource_requests WHERE client_id=? AND client_request_id=?",
                    (payload.client_id, payload.client_request_id),
                ).fetchone()
                if existing is not None:
                    decoded = self._request(existing)
                    existing_canonical = {
                        "source_job": decoded["source_job"],
                        "workload_id": decoded["workload"]["id"],
                        "workload_revision": decoded["workload"]["revision"],
                        "shape": decoded["shape"],
                        "priority_class": decoded["priority_class"],
                        "deadline_at": decoded["deadline_at"],
                    }
                    if existing_canonical != canonical:
                        raise ResourceConflict("client_request_id was already used with a different payload")
                    connection.commit()
                    return decoded, False
                connection.execute(
                    "INSERT INTO resource_requests(request_id,client_id,client_request_id,source_job_json,workload_id,"
                    "workload_revision,shape_json,priority_class,priority_value,deadline_at,state,reason_code,"
                    "reason_message,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?, 'SUBMITTED', 'ACCEPTED', ?,?,?)",
                    (
                        request_id,
                        payload.client_id,
                        payload.client_request_id,
                        _json(payload.source_job),
                        workload["id"],
                        int(workload["revision"]),
                        _json(normalized_shape),
                        priority_class,
                        priority_value,
                        payload.deadline_at,
                        "Resource request accepted",
                        now,
                        now,
                    ),
                )
                self._event(connection, request_id=request_id, event_type="request.created", actor=payload.client_id, after="SUBMITTED")
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return self.get_request(request_id), True

    def get_request(self, request_id: str) -> dict[str, Any]:
        with self.connect() as connection:
            row = connection.execute("SELECT * FROM resource_requests WHERE request_id=?", (request_id,)).fetchone()
            allocation = connection.execute(
                "SELECT * FROM resource_allocations WHERE request_id=?", (request_id,)
            ).fetchone()
            lease = None
            if allocation is not None:
                lease = connection.execute(
                    "SELECT * FROM resource_leases WHERE allocation_id=?", (allocation["allocation_id"],)
                ).fetchone()
        if row is None:
            raise ResourceNotFound(request_id)
        result = self._request(row)
        result["allocation"] = self._allocation(allocation, lease) if allocation else None
        return result

    def find_client_request(self, client_id: str, client_request_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT request_id FROM resource_requests WHERE client_id=? AND client_request_id=?",
                (client_id, client_request_id),
            ).fetchone()
        return self.get_request(str(row["request_id"])) if row else None

    def pending_counts(self, client_id: str) -> tuple[int, int]:
        states = ("SUBMITTED", "PLANNING", "WAITING", "DRAINING", "PREPARING")
        placeholders = ",".join("?" for _ in states)
        with self.connect() as connection:
            total = connection.execute(
                f"SELECT COUNT(*) AS count FROM resource_requests WHERE state IN ({placeholders})",  # noqa: S608
                states,
            ).fetchone()["count"]
            client = connection.execute(
                f"SELECT COUNT(*) AS count FROM resource_requests WHERE client_id=? AND state IN ({placeholders})",  # noqa: S608
                (client_id, *states),
            ).fetchone()["count"]
        return int(total), int(client)

    def list_requests(self, states: list[str] | None = None, limit: int = 200) -> list[dict[str, Any]]:
        query = "SELECT request_id FROM resource_requests"
        params: list[Any] = []
        if states:
            placeholders = ",".join("?" for _ in states)
            query += f" WHERE state IN ({placeholders})"  # noqa: S608
            params.extend(states)
        query += " ORDER BY priority_value DESC,created_at LIMIT ?"
        params.append(max(1, min(2000, int(limit))))
        with self.connect() as connection:
            ids = [str(row["request_id"]) for row in connection.execute(query, params).fetchall()]
        return [self.get_request(request_id) for request_id in ids]

    def update_request_state(
        self,
        request_id: str,
        state: str,
        reason_code: str,
        reason_message: str,
        *,
        actor: str = "scheduler",
        terminal: bool = False,
    ) -> dict[str, Any]:
        now = utc_now()
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT state FROM resource_requests WHERE request_id=?", (request_id,)
                ).fetchone()
                if row is None:
                    raise ResourceNotFound(request_id)
                before = str(row["state"])
                connection.execute(
                    "UPDATE resource_requests SET state=?,reason_code=?,reason_message=?,updated_at=?,terminal_at=? WHERE request_id=?",
                    (state, reason_code, reason_message, now, now if terminal else None, request_id),
                )
                self._event(
                    connection,
                    request_id=request_id,
                    event_type="request.state",
                    actor=actor,
                    before=before,
                    after=state,
                    reason=reason_code,
                    details={"message": reason_message},
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return self.get_request(request_id)

    def allocate(
        self,
        request_id: str,
        *,
        profile_id: str | None,
        devices: list[dict[str, Any]],
        predicted: dict[str, Any],
        runtime_instance_id: str | None,
        endpoint: str | None,
        score: float,
        explanation: dict[str, Any],
        owner_id: str,
        lease_ttl_seconds: int,
    ) -> dict[str, Any]:
        now = utc_now()
        allocation_id = "al_" + uuid.uuid4().hex
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                request = connection.execute(
                    "SELECT state FROM resource_requests WHERE request_id=?", (request_id,)
                ).fetchone()
                if request is None:
                    raise ResourceNotFound(request_id)
                if str(request["state"]) not in {"SUBMITTED", "PLANNING", "WAITING", "DRAINING", "PREPARING"}:
                    raise ResourceConflict(f"request {request_id} is not allocatable from state {request['state']}")
                if connection.execute(
                    "SELECT 1 FROM resource_allocations WHERE request_id=?", (request_id,)
                ).fetchone():
                    raise ResourceConflict(f"request {request_id} already has an allocation")
                for device in devices:
                    device_id = str(device["device_id"])
                    row = connection.execute(
                        "SELECT administrative_state,schedulable_memory_mib FROM resource_devices WHERE device_id=?",
                        (device_id,),
                    ).fetchone()
                    if row is None or str(row["administrative_state"]) != "online":
                        raise ResourceConflict(f"device {device_id} is not online")
                    conflicts = connection.execute(
                        "SELECT ad.exclusive_use,a.allocation_id FROM resource_allocation_devices ad "
                        "JOIN resource_allocations a ON a.allocation_id=ad.allocation_id "
                        f"WHERE ad.device_id=? AND a.state IN ({','.join('?' for _ in ACTIVE_ALLOCATION_STATES)})",
                        (device_id, *sorted(ACTIVE_ALLOCATION_STATES)),
                    ).fetchall()
                    if bool(device.get("exclusive_use")) and conflicts:
                        raise ResourceConflict(f"device {device_id} already has an active allocation")
                    if any(bool(existing["exclusive_use"]) for existing in conflicts):
                        raise ResourceConflict(f"device {device_id} has an exclusive allocation")
                    reserved = connection.execute(
                        "SELECT COALESCE(SUM(ad.reserved_memory_mib),0) AS reserved FROM resource_allocation_devices ad "
                        "JOIN resource_allocations a ON a.allocation_id=ad.allocation_id "
                        f"WHERE ad.device_id=? AND a.state IN ({','.join('?' for _ in ACTIVE_ALLOCATION_STATES)})",
                        (device_id, *sorted(ACTIVE_ALLOCATION_STATES)),
                    ).fetchone()
                    if int(reserved["reserved"] or 0) + int(device["reserved_memory_mib"]) > int(row["schedulable_memory_mib"]):
                        raise ResourceConflict(f"device {device_id} lacks schedulable VRAM")
                counter = connection.execute(
                    "UPDATE resource_counters SET counter_value=counter_value+1 WHERE counter_key='fencing_token' RETURNING counter_value"
                ).fetchone()
                fencing = int(counter["counter_value"])
                connection.execute(
                    "INSERT INTO resource_allocations(allocation_id,request_id,profile_id,device_set_json,predicted_json,"
                    "runtime_instance_id,endpoint,placement_score,explanation_json,fencing_token,state,created_at,updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?, 'READY',?,?)",
                    (
                        allocation_id,
                        request_id,
                        profile_id,
                        _json([row["device_id"] for row in devices]),
                        _json(predicted),
                        runtime_instance_id,
                        endpoint,
                        float(score),
                        _json(explanation),
                        fencing,
                        now,
                        now,
                    ),
                )
                for device in devices:
                    connection.execute(
                        "INSERT INTO resource_allocation_devices(allocation_id,device_id,reserved_memory_mib,exclusive_use) VALUES (?,?,?,?)",
                        (
                            allocation_id,
                            device["device_id"],
                            int(device["reserved_memory_mib"]),
                            int(bool(device["exclusive_use"])),
                        ),
                    )
                connection.execute(
                    "INSERT INTO resource_leases(allocation_id,owner_id,fencing_token,state,issued_at,heartbeat_at,expires_at) "
                    "VALUES (?,?,?,'ACTIVE',?,?,?)",
                    (allocation_id, owner_id, fencing, now, now, utc_after(lease_ttl_seconds)),
                )
                connection.execute(
                    "UPDATE resource_requests SET state='READY',reason_code='ALLOCATION_READY',"
                    "reason_message='Resources allocated and ready',updated_at=? WHERE request_id=?",
                    (now, request_id),
                )
                self._event(
                    connection,
                    request_id=request_id,
                    allocation_id=allocation_id,
                    event_type="allocation.ready",
                    actor="scheduler",
                    before=str(request["state"]),
                    after="READY",
                    reason="ALLOCATION_READY",
                    details={"devices": [row["device_id"] for row in devices], "fencing_token": fencing},
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return self.get_request(request_id)

    def heartbeat(self, request_id: str, fencing_token: int, ttl_seconds: int, progress: float | None = None) -> dict[str, Any]:
        now = utc_now()
        with self.connect() as connection, connection:
            row = connection.execute(
                "SELECT a.allocation_id,a.state,l.fencing_token,l.state AS lease_state FROM resource_allocations a "
                "JOIN resource_leases l ON l.allocation_id=a.allocation_id WHERE a.request_id=?",
                (request_id,),
            ).fetchone()
            if row is None:
                raise ResourceNotFound(request_id)
            if int(row["fencing_token"]) != int(fencing_token) or str(row["lease_state"]) != "ACTIVE":
                raise ResourceConflict("stale or inactive fencing token")
            connection.execute(
                "UPDATE resource_leases SET heartbeat_at=?,expires_at=? WHERE allocation_id=? AND fencing_token=?",
                (now, utc_after(ttl_seconds), row["allocation_id"], fencing_token),
            )
            if str(row["state"]) == "READY":
                connection.execute(
                    "UPDATE resource_allocations SET state='RUNNING',updated_at=? WHERE allocation_id=?",
                    (now, row["allocation_id"]),
                )
                connection.execute(
                    "UPDATE resource_requests SET state='RUNNING',reason_code='CLIENT_RUNNING',"
                    "reason_message='Client confirmed workload is running',updated_at=? WHERE request_id=?",
                    (now, request_id),
                )
            self._event(
                connection,
                request_id=request_id,
                allocation_id=str(row["allocation_id"]),
                event_type="lease.heartbeat",
                actor="client",
                details={"progress": progress} if progress is not None else {},
            )
        return self.get_request(request_id)

    def resume_quarantined(
        self,
        request_id: str,
        fencing_token: int,
        ttl_seconds: int,
        recovery_grace_seconds: int,
    ) -> dict[str, Any]:
        now = utc_now()
        oldest = utc_after(-max(0, recovery_grace_seconds))
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT a.allocation_id,a.state,l.fencing_token,l.state AS lease_state,r.state AS request_state,"
                    "r.terminal_at FROM resource_allocations a JOIN resource_leases l ON l.allocation_id=a.allocation_id "
                    "JOIN resource_requests r ON r.request_id=a.request_id WHERE a.request_id=?",
                    (request_id,),
                ).fetchone()
                if row is None:
                    raise ResourceNotFound(request_id)
                if int(row["fencing_token"]) != int(fencing_token):
                    raise ResourceConflict("stale fencing token")
                if (
                    str(row["state"]) != "QUARANTINED"
                    or str(row["lease_state"]) != "EXPIRED"
                    or str(row["request_state"]) != "EXPIRED"
                ):
                    raise ResourceConflict("allocation is not an expired quarantine")
                if not row["terminal_at"] or str(row["terminal_at"]) < oldest:
                    raise ResourceConflict("allocation recovery grace period has elapsed")
                connection.execute(
                    "UPDATE resource_leases SET state='ACTIVE',heartbeat_at=?,expires_at=?,released_at=NULL "
                    "WHERE allocation_id=?",
                    (now, utc_after(ttl_seconds), row["allocation_id"]),
                )
                connection.execute(
                    "UPDATE resource_allocations SET state='RUNNING',updated_at=? WHERE allocation_id=?",
                    (now, row["allocation_id"]),
                )
                connection.execute(
                    "UPDATE resource_requests SET state='RUNNING',reason_code='LEASE_RECOVERED',"
                    "reason_message='Client recovered its quarantined allocation',cancel_requested=0,"
                    "updated_at=?,terminal_at=NULL WHERE request_id=?",
                    (now, request_id),
                )
                self._event(
                    connection,
                    request_id=request_id,
                    allocation_id=str(row["allocation_id"]),
                    event_type="lease.recovered",
                    actor="client",
                    before="EXPIRED",
                    after="RUNNING",
                    reason="LEASE_RECOVERED",
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return self.get_request(request_id)

    def reclaim_quarantined(
        self,
        request_id: str,
        fencing_token: int,
        details: dict[str, Any],
    ) -> dict[str, Any]:
        """Release an expired quarantine after the broker verifies backend idleness."""
        now = utc_now()
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT a.allocation_id,a.state,l.fencing_token,l.state AS lease_state,r.state AS request_state "
                    "FROM resource_allocations a JOIN resource_leases l ON l.allocation_id=a.allocation_id "
                    "JOIN resource_requests r ON r.request_id=a.request_id WHERE a.request_id=?",
                    (request_id,),
                ).fetchone()
                if row is None:
                    raise ResourceNotFound(request_id)
                if int(row["fencing_token"]) != int(fencing_token):
                    raise ResourceConflict("stale fencing token")
                if (
                    str(row["state"]) != "QUARANTINED"
                    or str(row["lease_state"]) != "EXPIRED"
                    or str(row["request_state"]) != "EXPIRED"
                ):
                    raise ResourceConflict("allocation is not an expired quarantine")
                connection.execute(
                    "UPDATE resource_leases SET state='RELEASED',released_at=?,heartbeat_at=? WHERE allocation_id=?",
                    (now, now, row["allocation_id"]),
                )
                connection.execute(
                    "UPDATE resource_allocations SET state='RELEASED',released_at=?,updated_at=? WHERE allocation_id=?",
                    (now, now, row["allocation_id"]),
                )
                connection.execute(
                    "UPDATE resource_requests SET state='FAILED',reason_code='OPERATOR_RECLAIMED',"
                    "reason_message='Expired allocation was verified idle and reclaimed',updated_at=?,terminal_at=? "
                    "WHERE request_id=?",
                    (now, now, request_id),
                )
                self._event(
                    connection,
                    request_id=request_id,
                    allocation_id=str(row["allocation_id"]),
                    event_type="allocation.reclaimed",
                    actor="operator",
                    before="QUARANTINED",
                    after="FAILED",
                    reason="OPERATOR_RECLAIMED",
                    details=details,
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return self.get_request(request_id)

    def mark_releasing(self, request_id: str, fencing_token: int) -> dict[str, Any]:
        now = utc_now()
        with self.connect() as connection, connection:
            row = connection.execute(
                "SELECT a.allocation_id,a.state,l.fencing_token,l.state AS lease_state FROM resource_allocations a "
                "JOIN resource_leases l ON l.allocation_id=a.allocation_id WHERE a.request_id=?",
                (request_id,),
            ).fetchone()
            if row is None:
                raise ResourceNotFound(request_id)
            if int(row["fencing_token"]) != int(fencing_token) or str(row["lease_state"]) != "ACTIVE":
                raise ResourceConflict("stale or inactive fencing token")
            if str(row["state"]) != "RELEASING":
                connection.execute(
                    "UPDATE resource_allocations SET state='RELEASING',updated_at=? WHERE allocation_id=?",
                    (now, row["allocation_id"]),
                )
                connection.execute(
                    "UPDATE resource_requests SET state='RELEASING',reason_code='VERIFYING_RELEASE',"
                    "reason_message='Verifying backend idle state and memory release',updated_at=? WHERE request_id=?",
                    (now, request_id),
                )
                self._event(
                    connection,
                    request_id=request_id,
                    allocation_id=str(row["allocation_id"]),
                    event_type="allocation.releasing",
                    actor="scheduler",
                    before=str(row["state"]),
                    after="RELEASING",
                    reason="VERIFYING_RELEASE",
                )
        return self.get_request(request_id)

    def release(self, request_id: str, fencing_token: int, outcome: str, details: dict[str, Any]) -> dict[str, Any]:
        terminal_state = {"completed": "COMPLETED", "failed": "FAILED", "canceled": "CANCELED"}[outcome]
        now = utc_now()
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT a.allocation_id,a.state,l.fencing_token,l.state AS lease_state FROM resource_allocations a "
                    "JOIN resource_leases l ON l.allocation_id=a.allocation_id WHERE a.request_id=?",
                    (request_id,),
                ).fetchone()
                if row is None:
                    raise ResourceNotFound(request_id)
                if int(row["fencing_token"]) != int(fencing_token) or str(row["lease_state"]) != "ACTIVE":
                    raise ResourceConflict("stale or inactive fencing token")
                connection.execute(
                    "UPDATE resource_leases SET state='RELEASED',released_at=?,heartbeat_at=? WHERE allocation_id=?",
                    (now, now, row["allocation_id"]),
                )
                connection.execute(
                    "UPDATE resource_allocations SET state='RELEASED',released_at=?,updated_at=? WHERE allocation_id=?",
                    (now, now, row["allocation_id"]),
                )
                connection.execute(
                    "UPDATE resource_requests SET state=?,reason_code=?,reason_message=?,updated_at=?,terminal_at=? WHERE request_id=?",
                    (terminal_state, f"CLIENT_{terminal_state}", f"Client reported {outcome}", now, now, request_id),
                )
                self._event(
                    connection,
                    request_id=request_id,
                    allocation_id=str(row["allocation_id"]),
                    event_type=f"allocation.{outcome}",
                    actor="client",
                    before=str(row["state"]),
                    after=terminal_state,
                    details=details,
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return self.get_request(request_id)

    def cancel(self, request_id: str, actor: str) -> dict[str, Any]:
        current = self.get_request(request_id)
        if current["state"] in {"COMPLETED", "CANCELED", "REJECTED", "FAILED", "EXPIRED"}:
            return current
        if current.get("allocation"):
            with self.connect() as connection, connection:
                connection.execute(
                    "UPDATE resource_requests SET cancel_requested=1,reason_code='CANCEL_REQUESTED',"
                    "reason_message='Cancellation requested; allocation remains held until backend release',updated_at=? "
                    "WHERE request_id=?",
                    (utc_now(), request_id),
                )
            return self.get_request(request_id)
        return self.update_request_state(
            request_id,
            "CANCELED",
            "CANCELED_BEFORE_ALLOCATION",
            "Canceled before resources were allocated",
            actor=actor,
            terminal=True,
        )

    def expire_stale_leases(self, now: str | None = None) -> list[str]:
        threshold = now or utc_now()
        expired: list[str] = []
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                rows = connection.execute(
                    "SELECT a.request_id,a.allocation_id FROM resource_leases l "
                    "JOIN resource_allocations a ON a.allocation_id=l.allocation_id "
                    "WHERE l.state='ACTIVE' AND l.expires_at<=?",
                    (threshold,),
                ).fetchall()
                for row in rows:
                    request_id = str(row["request_id"])
                    expired.append(request_id)
                    connection.execute(
                        "UPDATE resource_leases SET state='EXPIRED',released_at=? WHERE allocation_id=?",
                        (threshold, row["allocation_id"]),
                    )
                    connection.execute(
                        "UPDATE resource_allocations SET state='QUARANTINED',updated_at=? WHERE allocation_id=?",
                        (threshold, row["allocation_id"]),
                    )
                    connection.execute(
                        "UPDATE resource_requests SET state='EXPIRED',reason_code='LEASE_EXPIRED_QUARANTINED',"
                        "reason_message='Lease expired; resources are quarantined pending reconciliation',"
                        "updated_at=?,terminal_at=? WHERE request_id=?",
                        (threshold, threshold, request_id),
                    )
                    self._event(
                        connection,
                        request_id=request_id,
                        allocation_id=str(row["allocation_id"]),
                        event_type="lease.expired",
                        actor="reconciler",
                        after="EXPIRED",
                        reason="LEASE_EXPIRED_QUARANTINED",
                    )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return expired

    def list_allocations(self, active_only: bool = False) -> list[dict[str, Any]]:
        query = "SELECT a.*,l.owner_id,l.state AS lease_state,l.heartbeat_at,l.expires_at,l.released_at AS lease_released_at FROM resource_allocations a LEFT JOIN resource_leases l ON l.allocation_id=a.allocation_id"
        params: tuple[Any, ...] = ()
        if active_only:
            query += f" WHERE a.state IN ({','.join('?' for _ in ACTIVE_ALLOCATION_STATES)})"  # noqa: S608
            params = tuple(sorted(ACTIVE_ALLOCATION_STATES))
        query += " ORDER BY a.created_at DESC"
        with self.connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [self._allocation_joined(row) for row in rows]

    def list_events(self, request_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        query = "SELECT * FROM resource_events"
        params: list[Any] = []
        if request_id:
            query += " WHERE request_id=?"
            params.append(request_id)
        query += " ORDER BY event_id DESC LIMIT ?"
        params.append(max(1, min(2000, int(limit))))
        with self.connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [
            {
                **dict(row),
                "details": _loads(row["details_json"], {}),
            }
            for row in rows
        ]

    def active_reserved_by_device(self) -> dict[str, dict[str, int | bool]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT ad.device_id,COALESCE(SUM(ad.reserved_memory_mib),0) AS reserved,"
                "MAX(ad.exclusive_use) AS exclusive FROM resource_allocation_devices ad "
                "JOIN resource_allocations a ON a.allocation_id=ad.allocation_id "
                f"WHERE a.state IN ({','.join('?' for _ in ACTIVE_ALLOCATION_STATES)}) GROUP BY ad.device_id",
                tuple(sorted(ACTIVE_ALLOCATION_STATES)),
            ).fetchall()
        return {
            str(row["device_id"]): {"reserved_memory_mib": int(row["reserved"]), "exclusive": bool(row["exclusive"])}
            for row in rows
        }

    @staticmethod
    def _event(
        connection: sqlite3.Connection,
        *,
        event_type: str,
        actor: str,
        request_id: str | None = None,
        allocation_id: str | None = None,
        runtime_id: str | None = None,
        before: str | None = None,
        after: str | None = None,
        reason: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        connection.execute(
            "INSERT INTO resource_events(request_id,allocation_id,runtime_id,event_type,reason_code,actor,"
            "before_state,after_state,details_json,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                request_id,
                allocation_id,
                runtime_id,
                event_type,
                reason,
                actor,
                before,
                after,
                _json(details or {}),
                utc_now(),
            ),
        )

    @staticmethod
    def _device(row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        result["capabilities"] = _loads(result.pop("capabilities_json", "{}"), {})
        return result

    @staticmethod
    def _runtime(row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        result["devices"] = _loads(result.pop("device_set_json", "[]"), [])
        result["accepting_work"] = bool(result["accepting_work"])
        result["pinned"] = bool(result["pinned"])
        result["preemptible"] = bool(result["preemptible"])
        return result

    @staticmethod
    def _profile(row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        result["shape"] = _loads(result.pop("shape_json", "{}"), {})
        result["exclusive_gpu"] = bool(result["exclusive_gpu"])
        return result

    @staticmethod
    def _measurement(row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        for key in ("shape", "baseline", "peak", "steady", "release"):
            result[key] = _loads(result.pop(f"{key}_json", "{}"), {})
        return result

    @staticmethod
    def _request(row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        return {
            "request_id": result["request_id"],
            "client_id": result["client_id"],
            "client_request_id": result["client_request_id"],
            "source_job": _loads(result["source_job_json"], {}),
            "workload": {"id": result["workload_id"], "revision": result["workload_revision"]},
            "shape": _loads(result["shape_json"], {}),
            "priority_class": result["priority_class"],
            "priority_value": result["priority_value"],
            "deadline_at": result["deadline_at"],
            "state": result["state"],
            "reason": {"code": result["reason_code"], "message": result["reason_message"]},
            "cancel_requested": bool(result["cancel_requested"]),
            "created_at": result["created_at"],
            "updated_at": result["updated_at"],
            "terminal_at": result["terminal_at"],
        }

    @staticmethod
    def _allocation(row: sqlite3.Row, lease: sqlite3.Row | None) -> dict[str, Any]:
        result = {
            "allocation_id": row["allocation_id"],
            "profile_id": row["profile_id"],
            "devices": _loads(row["device_set_json"], []),
            "predicted": _loads(row["predicted_json"], {}),
            "runtime_instance_id": row["runtime_instance_id"],
            "endpoint": row["endpoint"],
            "placement_score": row["placement_score"],
            "explanation": _loads(row["explanation_json"], {}),
            "fencing_token": row["fencing_token"],
            "state": row["state"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "released_at": row["released_at"],
        }
        if lease:
            result["lease"] = {
                "owner_id": lease["owner_id"],
                "fencing_token": lease["fencing_token"],
                "state": lease["state"],
                "issued_at": lease["issued_at"],
                "heartbeat_at": lease["heartbeat_at"],
                "expires_at": lease["expires_at"],
                "released_at": lease["released_at"],
            }
        return result

    @staticmethod
    def _allocation_joined(row: sqlite3.Row) -> dict[str, Any]:
        result = {
            "allocation_id": row["allocation_id"],
            "request_id": row["request_id"],
            "profile_id": row["profile_id"],
            "devices": _loads(row["device_set_json"], []),
            "predicted": _loads(row["predicted_json"], {}),
            "runtime_instance_id": row["runtime_instance_id"],
            "endpoint": row["endpoint"],
            "placement_score": row["placement_score"],
            "explanation": _loads(row["explanation_json"], {}),
            "fencing_token": row["fencing_token"],
            "state": row["state"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "released_at": row["released_at"],
        }
        if row["owner_id"] is not None:
            result["lease"] = {
                "owner_id": row["owner_id"],
                "state": row["lease_state"],
                "heartbeat_at": row["heartbeat_at"],
                "expires_at": row["expires_at"],
                "released_at": row["lease_released_at"],
            }
        return result
