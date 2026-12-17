from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from llm_manager.resources.activity import ACTIVITY, RuntimeDrainingError
from llm_manager.resources.api import build_resource_router
from llm_manager.resources.broker import ResourceBroker, ResourceManagerDisabled
from llm_manager.resources.lifecycle import LifecycleManager, RuntimeProbe
from llm_manager.resources.schemas import (
    BenchmarkSessionCreate,
    HeartbeatRequest,
    LeaseAction,
    MeasurementCreate,
    ProfileUpsert,
    ResourceRequestCreate,
    WorkloadRef,
)
from llm_manager.resources.store import ResourceConflict
from llm_manager.resources.telemetry import TelemetryCollector
from llm_manager.runtime_store import RUNTIME_SCHEMA_VERSION, SQLiteRuntimeStore

REGISTRY = Path(__file__).resolve().parents[1] / "config" / "resource_registry.json"


class StaticTelemetry:
    def __init__(self, *, free_mib: int = 24576, available_ram_mib: int = 60000, confidence: str = "verified"):
        self.free_mib = free_mib
        self.available_ram_mib = available_ram_mib
        self.confidence = confidence

    def snapshot(self, *, force: bool = False):
        return {
            "observed_at": "2026-08-06T00:00:00Z",
            "confidence": self.confidence,
            "provider": "test",
            "provider_error": None,
            "circuit": {"state": "closed", "failure_count": 0, "retry_after_seconds": 0},
            "host_memory": {"available_mib": self.available_ram_mib, "total_mib": 65536},
            "devices": [
                {
                    "device_id": f"cuda:physical:{index}",
                    "physical_index": index,
                    "total_memory_mib": 24576,
                    "schedulable_memory_mib": 23040,
                    "free_memory_mib": self.free_mib,
                    "used_memory_mib": 24576 - self.free_mib,
                    "telemetry_confidence": self.confidence,
                }
                for index in (0, 1)
            ],
        }


class ReadyLifecycle:
    def __init__(self, store):
        self.store = store

    def prepare(self, workload, devices, shape):
        runtime_id = f"test-{workload['runtime_id']}-{'-'.join(devices) or 'cpu'}"
        instance = self.store.upsert_runtime(
            {
                "runtime_id": runtime_id,
                "definition_id": workload["runtime_id"],
                "definition_revision": 1,
                "devices": devices,
                "model_identity": str(shape.get("model") or shape.get("profile_id") or "test"),
                "endpoint": "http://127.0.0.1:9999",
                "unit_name": None,
                "observed_state": "ready",
                "desired_state": "on-demand",
                "accepting_work": True,
                "pinned": False,
                "configuration_fingerprint": None,
            }
        )
        return (
            instance,
            RuntimeProbe(True, "http://127.0.0.1:9999", str(shape.get("model") or shape.get("profile_id") or "test"), None),
        )

    def resolve_instance(self, definition, devices, eligible_instance_ids=None):
        return None

    def probe(self, definition, endpoint):
        return RuntimeProbe(False, endpoint, None, "not started in unit tests")

    def begin_drain(self, runtime):
        return False

    def active_work(self, runtime):
        return False, True

    def unload(self, runtime):
        return RuntimeProbe(True, runtime.get("endpoint"), None, None)


def broker(tmp_path: Path) -> ResourceBroker:
    instance = ResourceBroker(tmp_path / "runtime.db", REGISTRY, telemetry=StaticTelemetry())
    instance.store.update_control(
        True,
        expected_version=1,
        actor="test",
        reason="Enable resource scheduling for existing broker tests",
    )
    instance.lifecycle = ReadyLifecycle(instance.store)
    for runtime in instance.store.list_runtimes():
        instance.store.update_runtime(runtime["runtime_id"], observed_state="stopped")
    return instance


def h3_request(client_request_id: str = "job-1") -> ResourceRequestCreate:
    return ResourceRequestCreate(
        client_id="creative-studio",
        client_request_id=client_request_id,
        source_job={"kind": "video", "id": client_request_id},
        workload=WorkloadRef(id="creative.h3.t2va", revision=1),
        shape={"profile_id": "minimax-h3-t2va", "width": 608, "height": 352, "frames": 75, "steps": 30},
    )


def a1111_request(client_request_id: str = "image-job-1") -> ResourceRequestCreate:
    return ResourceRequestCreate(
        client_id="creative-studio",
        client_request_id=client_request_id,
        source_job={"kind": "image", "id": client_request_id},
        workload=WorkloadRef(id="creative.a1111.image", revision=1),
        shape={
            "profile_id": "test-sdxl",
            "model": "test.safetensors",
            "width": 1344,
            "height": 768,
            "steps": 20,
            "batch_size": 1,
            "controlnet": False,
            "upscale": False,
        },
    )


def test_schema_v3_creates_resource_tables(tmp_path: Path):
    store = SQLiteRuntimeStore(tmp_path / "runtime.db")
    assert store.schema_version() == RUNTIME_SCHEMA_VERSION
    with store.connect() as connection:
        tables = {
            str(row["name"])
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    assert {
        "resource_devices",
        "resource_profiles",
        "resource_requests",
        "resource_allocations",
        "resource_leases",
        "resource_events",
        "resource_control",
    }.issubset(tables)


def test_resource_manager_defaults_off_and_control_is_versioned(tmp_path: Path):
    manager = ResourceBroker(tmp_path / "control.db", REGISTRY, telemetry=StaticTelemetry())
    initial = manager.control_status()
    assert initial["manager_enabled"] is False
    assert initial["worker_running"] is False
    assert manager.start() is False

    enabled = manager.set_control(
        True,
        expected_version=initial["version"],
        actor="operator",
        reason="controlled test enable",
    )
    assert enabled["manager_enabled"] is True
    assert enabled["worker_running"] is True

    with pytest.raises(ResourceConflict, match="version changed"):
        manager.set_control(
            False,
            expected_version=initial["version"],
            actor="stale-client",
            reason="stale request",
        )

    disabled = manager.set_control(
        False,
        expected_version=enabled["version"],
        actor="operator",
        reason="controlled test disable",
    )
    assert disabled["manager_enabled"] is False
    assert disabled["worker_running"] is False
    events = manager.store.list_events(limit=10)
    assert [row["event_type"] for row in events[:2]] == [
        "resource_manager.disabled",
        "resource_manager.enabled",
    ]


def test_disabled_manager_refuses_admission_and_scheduler_without_lifecycle_calls(tmp_path: Path):
    manager = ResourceBroker(tmp_path / "disabled.db", REGISTRY, telemetry=StaticTelemetry())

    class NoMutationLifecycle(ReadyLifecycle):
        def prepare(self, *_args, **_kwargs):
            pytest.fail("disabled manager must not prepare a runtime")

        def begin_drain(self, *_args, **_kwargs):
            pytest.fail("disabled manager must not drain a runtime")

        def unload(self, *_args, **_kwargs):
            pytest.fail("disabled manager must not unload a runtime")

    manager.lifecycle = NoMutationLifecycle(manager.store)
    with pytest.raises(ResourceManagerDisabled, match="resource manager is disabled"):
        manager.create_request(h3_request("disabled"))
    with pytest.raises(ResourceManagerDisabled, match="resource manager is disabled"):
        manager.tick()
    with pytest.raises(ResourceManagerDisabled, match="resource manager is disabled"):
        manager.reconcile()


def test_disabling_does_not_unload_when_active_lease_finishes(tmp_path: Path):
    manager = broker(tmp_path)
    request = manager.create_request(h3_request("finish-while-disabled"))
    token = request["allocation"]["fencing_token"]
    control = manager.store.get_control()
    manager.store.update_control(
        False,
        expected_version=control["version"],
        actor="test",
        reason="prove cleanup is metadata-only while disabled",
    )

    class CleanupWithoutUnload(ReadyLifecycle):
        def unload(self, *_args, **_kwargs):
            pytest.fail("finishing a lease while disabled must not unload its runtime")

    manager.lifecycle = CleanupWithoutUnload(manager.store)
    completed = manager.finish(
        request["request_id"],
        LeaseAction(fencing_token=token, details={"finished_while_disabled": True}),
        "completed",
    )
    assert completed["state"] == "COMPLETED"
    assert completed["allocation"]["state"] == "RELEASED"


def test_disabled_http_contract_is_typed_and_passive_status_stays_available(tmp_path: Path):
    manager = ResourceBroker(tmp_path / "disabled-http.db", REGISTRY, telemetry=StaticTelemetry())
    app = FastAPI()
    app.include_router(build_resource_router(lambda: manager))
    client = TestClient(app)

    assert client.get("/resources/status").status_code == 200
    assert client.get("/resources/topology").status_code == 200
    response = client.post("/resources/requests", json=h3_request("disabled-http").model_dump())
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "RESOURCE_MANAGER_DISABLED"

    initial = client.get("/resources/control").json()
    enabled = client.put(
        "/resources/control",
        json={
            "enabled": True,
            "expected_version": initial["version"],
            "actor": "test-client",
            "reason": "exercise HTTP transition",
        },
    )
    assert enabled.status_code == 200
    assert enabled.json()["manager_enabled"] is True
    current = enabled.json()
    disabled = client.put(
        "/resources/control",
        json={
            "enabled": False,
            "expected_version": current["version"],
            "actor": "test-client",
            "reason": "restore disabled state",
        },
    )
    assert disabled.json()["manager_enabled"] is False


def test_request_gets_fenced_exclusive_allocation_and_completes(tmp_path: Path):
    manager = broker(tmp_path)
    request = manager.create_request(h3_request())

    assert request["state"] == "READY"
    assert len(request["allocation"]["devices"]) == 1
    assert request["allocation"]["predicted"]["confidence"] == "conservative"
    token = request["allocation"]["fencing_token"]

    running = manager.heartbeat(request["request_id"], HeartbeatRequest(fencing_token=token, progress=10))
    assert running["state"] == "RUNNING"

    with pytest.raises(ResourceConflict, match="stale"):
        manager.finish(request["request_id"], LeaseAction(fencing_token=token + 1), "completed")

    completed = manager.finish(
        request["request_id"],
        LeaseAction(fencing_token=token, details={"artifact_count": 1}),
        "completed",
    )
    assert completed["state"] == "COMPLETED"
    assert completed["allocation"]["state"] == "RELEASED"


def test_generation_lane_fails_over_second_exclusive_request_to_other_gpu(tmp_path: Path):
    manager = broker(tmp_path)
    first = manager.create_request(h3_request("first"))
    second = manager.create_request(h3_request("second"))

    assert first["state"] == "READY"
    assert first["allocation"]["devices"] == ["cuda:physical:1"]
    assert second["state"] == "READY"
    assert second["allocation"]["devices"] == ["cuda:physical:0"]


def test_capacity_error_reports_required_policy_and_observed_vram(tmp_path: Path):
    manager = broker(tmp_path)
    manager.upsert_profile(
        ProfileUpsert(
            workload={"id": "creative.h3.t2va", "revision": 1},
            runtime_id="creative-h3-comfy",
            model_identity="minimax-h3-t2va",
            shape=h3_request().shape,
            device_count=1,
            exclusive_gpu=True,
            vram_peak_mib=24300,
            ram_peak_mib=32000,
            safety_margin=0,
            confidence="measured",
        )
    )

    request = manager.create_request(h3_request())

    assert request["state"] == "WAITING"
    message = request["reason"]["message"]
    assert "requires 24300 MiB VRAM per device" in message
    assert "cuda:physical:1 policy permits 24192 MiB" in message
    assert "telemetry reports 24576 MiB free" in message


def test_client_request_id_is_idempotent_but_payload_must_match(tmp_path: Path):
    manager = broker(tmp_path)
    first = manager.create_request(h3_request("same"), schedule=False)
    repeated = manager.create_request(h3_request("same"), schedule=False)
    assert repeated["request_id"] == first["request_id"]

    changed = h3_request("same")
    changed.shape["frames"] = 99
    with pytest.raises(ResourceConflict, match="different payload"):
        manager.create_request(changed, schedule=False)


def test_expired_lease_is_quarantined_and_still_reserves_device(tmp_path: Path):
    manager = broker(tmp_path)
    request = manager.create_request(h3_request())
    allocation_id = request["allocation"]["allocation_id"]
    with manager.store.connect() as connection, connection:
        connection.execute(
            "UPDATE resource_leases SET expires_at='2000-01-01T00:00:00Z' WHERE allocation_id=?",
            (allocation_id,),
        )

    expired = manager.store.expire_stale_leases()
    assert expired == [request["request_id"]]
    current = manager.store.get_request(request["request_id"])
    assert current["state"] == "EXPIRED"
    assert current["allocation"]["state"] == "QUARANTINED"
    assert manager.store.active_reserved_by_device()

    recovered = manager.resume(
        request["request_id"],
        LeaseAction(fencing_token=request["allocation"]["fencing_token"]),
    )
    assert recovered["state"] == "RUNNING"
    assert recovered["allocation"]["state"] == "RUNNING"
    assert recovered["allocation"]["lease"]["state"] == "ACTIVE"


def test_quarantined_lease_recovery_rejects_stale_token(tmp_path: Path):
    manager = broker(tmp_path)
    request = manager.create_request(h3_request())
    with manager.store.connect() as connection, connection:
        connection.execute(
            "UPDATE resource_leases SET expires_at='2000-01-01T00:00:00Z' WHERE allocation_id=?",
            (request["allocation"]["allocation_id"],),
        )
    manager.store.expire_stale_leases()
    with pytest.raises(ResourceConflict, match="stale"):
        manager.resume(
            request["request_id"],
            LeaseAction(fencing_token=request["allocation"]["fencing_token"] + 1),
        )


def test_operator_can_reclaim_verified_idle_expired_quarantine(tmp_path: Path):
    manager = broker(tmp_path)
    request = manager.create_request(h3_request("reclaim-expired"))
    token = request["allocation"]["fencing_token"]
    with manager.store.connect() as connection, connection:
        connection.execute(
            "UPDATE resource_leases SET expires_at='2000-01-01T00:00:00Z' WHERE allocation_id=?",
            (request["allocation"]["allocation_id"],),
        )
    manager.store.expire_stale_leases()

    reclaimed = manager.reclaim_quarantined(
        request["request_id"],
        LeaseAction(fencing_token=token, details={"reason": "verified idle during recovery"}),
    )

    assert reclaimed["state"] == "FAILED"
    assert reclaimed["reason"]["code"] == "OPERATOR_RECLAIMED"
    assert reclaimed["allocation"]["state"] == "RELEASED"
    assert manager.store.active_reserved_by_device() == {}


def test_oom_measurement_marks_profile_unsafe(tmp_path: Path):
    manager = broker(tmp_path)
    profile = manager.upsert_profile(
        ProfileUpsert(**{
            "workload": {"id": "creative.h3.t2va", "revision": 1},
            "runtime_id": "creative-h3-comfy",
            "model_identity": "minimax-h3-t2va",
            "shape": {"profile_id": "minimax-h3-t2va", "width": 608, "height": 352, "frames": 75, "steps": 30},
            "device_count": 1,
            "exclusive_gpu": True,
            "vram_peak_mib": 22000,
            "ram_peak_mib": 32000,
        })
    )
    manager.add_measurement(
        profile["profile_id"],
        MeasurementCreate(**{
            "source": "controlled",
            "shape": profile["shape"],
            "outcome": "oom",
            "telemetry_confidence": "verified",
        }),
    )
    assert manager.store.get_profile(profile["profile_id"])["confidence"] == "unsafe"


def test_only_verified_controlled_samples_can_promote_profile(tmp_path: Path):
    manager = broker(tmp_path)
    request = manager.create_request(h3_request("profile-seed"), schedule=False)
    manager.schedule_request(request["request_id"], dry_run=True)
    profile = manager.store.list_profiles("creative.h3.t2va")[0]
    for peak in (21000, 21500, 22000):
        manager.add_measurement(
            profile["profile_id"],
            MeasurementCreate(
                source="controlled",
                shape=profile["shape"],
                peak={"vram_mib": peak, "ram_mib": 30000, "swap_mib": 0},
                outcome="success",
                telemetry_confidence="verified",
            ),
        )
    promoted = manager.store.promote_controlled_measurements(profile["profile_id"])
    assert promoted["confidence"] == "measured"
    assert promoted["vram_peak_mib"] == 22000
    assert promoted["safety_margin"] == 0.15


def test_stale_success_measurement_does_not_inflate_profile(tmp_path: Path):
    manager = broker(tmp_path)
    request = manager.create_request(h3_request("stale-profile-seed"), schedule=False)
    manager.schedule_request(request["request_id"], dry_run=True)
    profile = manager.store.list_profiles("creative.h3.t2va")[0]

    manager.add_measurement(
        profile["profile_id"],
        MeasurementCreate(
            source="production",
            shape=profile["shape"],
            peak={"vram_mib": 24500, "ram_mib": 30000, "swap_mib": 0},
            outcome="success",
            telemetry_confidence="stale",
        ),
    )

    unchanged = manager.store.get_profile(profile["profile_id"])
    assert unchanged["vram_peak_mib"] == profile["vram_peak_mib"]
    assert unchanged["sample_count"] == profile["sample_count"]


def test_activity_registry_rejects_new_work_while_draining():
    endpoint = "http://127.0.0.1:8500"
    ACTIVITY.reset()
    with ACTIVITY.track(endpoint):
        assert ACTIVITY.snapshot(endpoint)["in_flight"] == 1
    ACTIVITY.set_accepting(endpoint, False)
    with pytest.raises(RuntimeDrainingError):
        with ACTIVITY.track(endpoint):
            pass
    ACTIVITY.reset()


def test_telemetry_circuit_breaker_uses_stale_cache():
    class FailingProvider:
        name = "failing"
        calls = 0

        def collect(self):
            self.calls += 1
            raise TimeoutError("wedged")

    provider = FailingProvider()
    collector = TelemetryCollector(
        lambda: [
            {
                "id": "cuda:physical:0",
                "kind": "cuda",
                "physical_index": 0,
                "name": "GPU",
                "total_memory_mib": 24576,
                "safety_reserve_mib": 1024,
            }
        ],
        provider=provider,
        cache_seconds=0.001,
        base_backoff_seconds=60,
    )
    first = collector.snapshot(force=True)
    second = collector.snapshot(force=True)
    assert first["confidence"] == "partial"
    assert second["confidence"] == "stale"
    assert second["stale_reason"] == "circuit_open"
    assert provider.calls == 1


def test_stale_telemetry_never_advertises_cached_gpu_as_schedulable():
    collector = TelemetryCollector(lambda: [])
    collector._last = {
        "confidence": "verified",
        "devices": [
            {
                "device_id": "cuda:physical:0",
                "free_memory_mib": 24000,
                "telemetry_confidence": "verified",
                "schedulable": True,
            }
        ],
    }

    stale = collector._stale_snapshot("probe_in_progress")

    assert stale["confidence"] == "stale"
    assert stale["devices"][0]["telemetry_confidence"] == "stale"
    assert stale["devices"][0]["schedulable"] is False
    assert stale["devices"][0]["health_reason"] == "probe_in_progress"


def test_production_observation_records_incremental_vram(tmp_path: Path):
    manager = broker(tmp_path)
    captured = {}
    manager.store.add_measurement = lambda profile_id, payload: captured.update(
        {"profile_id": profile_id, "payload": payload}
    )
    manager._observations["allocation"] = {
        "request_id": "request",
        "profile_id": "profile",
        "devices": ["cuda:physical:0"],
        "started_monotonic": 0.0,
        "baseline": {"vram_mib": 842, "ram_mib": 10000},
        "peak": {"vram_mib": 23858, "ram_mib": 14000},
        "confidence": "verified",
    }

    manager._finish_observation(
        {
            "request_id": "request",
            "shape": {"model": "test"},
            "allocation": {
                "allocation_id": "allocation",
                "profile_id": "profile",
                "devices": ["cuda:physical:0"],
            },
        },
        "completed",
    )

    assert captured["profile_id"] == "profile"
    assert captured["payload"]["peak"]["vram_mib"] == 23016
    assert captured["payload"]["peak"]["ram_mib"] == 4000


def test_allocation_race_is_serialized_by_sqlite(tmp_path: Path):
    manager = broker(tmp_path)
    request = manager.create_request(h3_request(), schedule=False)
    plan = manager.schedule_request(request["request_id"], dry_run=True)["dry_run_plan"]
    assert plan["state"] == "READY"
    manager.schedule_request(request["request_id"])
    with manager.store.connect() as connection:
        count = connection.execute(
            "SELECT COUNT(*) AS count FROM resource_allocations WHERE request_id=?", (request["request_id"],)
        ).fetchone()["count"]
    assert count == 1


def test_dual_gpu_llm_allocation_is_atomic(tmp_path: Path):
    manager = broker(tmp_path)
    request = manager.create_request(
        ResourceRequestCreate(
            client_id="llm-manager",
            client_request_id="dual-llm",
            workload=WorkloadRef(id="llm.chat", revision=1),
            shape={"model": "large-model", "device_count": 2, "context_tokens": 32768},
        )
    )
    assert request["state"] == "READY"
    assert request["allocation"]["devices"] == ["cuda:physical:0", "cuda:physical:1"]
    assert manager.store.active_reserved_by_device().keys() == {
        "cuda:physical:0",
        "cuda:physical:1",
    }


def test_registry_allows_chat_and_creative_failover_across_healthy_gpus(tmp_path: Path):
    manager = ResourceBroker(tmp_path / "affinity.db", REGISTRY, telemetry=StaticTelemetry())
    workloads = manager.registry.document["workloads"]
    for workload in workloads:
        eligible = set(workload["placement"].get("eligible_devices") or [])
        if workload["kind"] in {"llm", "embedding"}:
            if workload["id"] == "llm.chat":
                instances = set(workload["placement"].get("runtime_instances") or [])
                assert instances == {"llm-chat", "llm-chat-gpu1", "llm-dual"}
                assert workload["placement"]["eligible_device_sets"] == [
                    ["cuda:physical:0"],
                    ["cuda:physical:1"],
                    ["cuda:physical:0", "cuda:physical:1"],
                ]
                assert manager.store.get_runtime("llm-chat")["devices"] == ["cuda:physical:0"]
                assert manager.store.get_runtime("llm-chat-gpu1")["devices"] == ["cuda:physical:1"]
            else:
                assert eligible == {"cuda:physical:0"}
        elif workload["kind"] in {"image", "video"}:
            assert eligible == {"cuda:physical:0", "cuda:physical:1"}


def test_on_demand_prepare_does_not_promote_runtime_to_always_ready(tmp_path: Path, monkeypatch):
    manager = broker(tmp_path)
    lifecycle = LifecycleManager(manager.registry, manager.store)
    manager.store.update_runtime(
        "creative-a1111-gpu1",
        observed_state="stopped",
        desired_state="on-demand",
    )
    monkeypatch.setattr(
        lifecycle,
        "probe",
        lambda _definition, endpoint: RuntimeProbe(True, endpoint, "test-checkpoint", None),
    )
    monkeypatch.setattr(
        lifecycle,
        "_systemd_state",
        lambda _unit: __import__("llm_manager.resources.lifecycle", fromlist=["SystemdState"]).SystemdState(
            True, 123, "active", "running"
        ),
    )
    workload = manager.registry.workload("creative.a1111.image", 1)
    runtime, probe = lifecycle.prepare(
        workload,
        ["cuda:physical:1"],
        {"profile_id": "default", "width": 1024, "height": 1024, "steps": 20},
    )
    assert probe.ready is True
    assert runtime["desired_state"] == "on-demand"


def test_restore_never_eviction_loops_two_desired_residents(tmp_path: Path):
    manager = broker(tmp_path)
    manager.store.update_runtime("llm-chat", observed_state="stopped", desired_state="ready")
    manager.store.update_runtime(
        "llm-embedding",
        observed_state="ready",
        desired_state="ready",
        model_identity="BAAI/bge-small-en-v1.5",
    )

    restored = manager._restore_desired(pending_count=0)

    chat = next(row for row in restored if row["runtime_id"] == "llm-chat")
    assert chat["ready"] is False
    assert "another desired resident" in chat["detail"]
    assert manager.store.get_runtime("llm-embedding")["observed_state"] == "ready"


def test_non_preemptible_runtime_blocks_conflicting_placement(tmp_path: Path):
    manager = broker(tmp_path)
    first = manager.create_request(h3_request("non-preemptible"))
    assert first["state"] == "READY"
    assert first["allocation"]["devices"] == ["cuda:physical:1"]

    for runtime_id in ("creative-h3-gpu0", "creative-h3-gpu1"):
        manager.store.update_runtime(
            runtime_id,
            observed_state="ready",
            accepting_work=True,
            preemptible=False,
        )
    waiting = manager.create_request(h3_request("both-non-preemptible"))
    assert waiting["state"] == "WAITING"
    assert "active/pinned runtimes" in waiting["reason"]["message"]


def test_partial_gpu_telemetry_keeps_surviving_device_schedulable(tmp_path: Path):
    class OneLostProvider:
        name = "one-lost"

        def collect_device(self, configured):
            if configured["id"] == "cuda:physical:0":
                raise RuntimeError("Unable to determine the device handle: GPU is lost")
            return {
                "physical_index": configured["physical_index"],
                "uuid": configured["uuid"],
                "pci_bus_id": configured["pci_bus_id"],
                "name": configured["name"],
                "total_memory_mib": 24576,
                "used_memory_mib": 1024,
                "free_memory_mib": 23552,
                "utilization_percent": 0,
                "temperature_c": 35,
                "power_watts": 20.0,
            }

    manager = ResourceBroker(tmp_path / "one-lost.db", REGISTRY)
    manager.store.update_control(True, expected_version=1, actor="test", reason="test one-card failover")
    manager.telemetry = TelemetryCollector(
        manager.registry.devices,
        provider=OneLostProvider(),
        cache_seconds=0.1,
        base_backoff_seconds=1,
    )
    manager.lifecycle = ReadyLifecycle(manager.store)
    manager._last_discovery_monotonic = __import__("time").monotonic()
    for runtime in manager.store.list_runtimes():
        manager.store.update_runtime(runtime["runtime_id"], observed_state="stopped")

    manager.telemetry.snapshot(force=True)
    topology = manager.topology()
    health = {row["device_id"]: row["health_state"] for row in topology["devices"]}
    assert health == {"cuda:physical:0": "lost", "cuda:physical:1": "healthy"}

    request = manager.create_request(a1111_request("one-lost"))
    assert request["state"] == "READY"
    assert request["allocation"]["devices"] == ["cuda:physical:1"]


def test_all_lost_gpu_telemetry_waits_without_static_capacity_fallback(tmp_path: Path):
    class AllLostProvider:
        name = "all-lost"

        def collect_device(self, _configured):
            raise RuntimeError("Unable to determine the device handle: GPU is lost")

    manager = ResourceBroker(tmp_path / "all-lost.db", REGISTRY)
    manager.store.update_control(True, expected_version=1, actor="test", reason="test lost-card guard")
    manager.telemetry = TelemetryCollector(
        manager.registry.devices,
        provider=AllLostProvider(),
        cache_seconds=0.1,
        base_backoff_seconds=1,
    )
    manager.lifecycle = ReadyLifecycle(manager.store)
    manager._last_discovery_monotonic = __import__("time").monotonic()
    for runtime in manager.store.list_runtimes():
        manager.store.update_runtime(runtime["runtime_id"], observed_state="stopped")

    request = manager.create_request(a1111_request("all-lost"))
    assert request["state"] == "WAITING"
    assert request["reason"]["code"] == "GPU_LOST"
    assert request.get("allocation") is None


def test_systemd_instance_probe_rejects_endpoint_owned_by_another_unit(tmp_path: Path, monkeypatch):
    manager = broker(tmp_path)
    lifecycle = LifecycleManager(manager.registry, manager.store)
    called = []
    monkeypatch.setattr(
        lifecycle,
        "_systemd_state",
        lambda _unit: __import__("llm_manager.resources.lifecycle", fromlist=["SystemdState"]).SystemdState(
            False, 0, "inactive", "dead"
        ),
    )
    monkeypatch.setattr(lifecycle, "probe", lambda *_args: called.append(True))
    definition = manager.registry.runtime("creative-comfy")
    instance = next(row for row in manager.registry.instances() if row["id"] == "creative-comfy-gpu1")

    result = lifecycle.probe_instance(definition, instance)

    assert result.ready is False
    assert "inactive/dead" in str(result.detail)
    assert called == []


def test_resource_http_contract(tmp_path: Path):
    manager = broker(tmp_path)
    app = FastAPI()
    app.include_router(build_resource_router(lambda: manager))
    client = TestClient(app)

    created = client.post("/resources/requests", json=h3_request("http-job").model_dump()).json()
    assert created["state"] == "READY"
    request_id = created["request_id"]
    token = created["allocation"]["fencing_token"]

    assert client.get("/resources/topology").status_code == 200
    assert client.get(f"/resources/requests/{request_id}").json()["allocation"]["devices"]
    assert client.post(
        f"/resources/requests/{request_id}/heartbeat",
        json={"fencing_token": token, "details": {}, "progress": 50},
    ).json()["state"] == "RUNNING"
    assert client.post(
        f"/resources/requests/{request_id}/complete",
        json={"fencing_token": token, "details": {"artifact_count": 1}},
    ).json()["state"] == "COMPLETED"


def test_benchmark_session_uses_low_priority_fenced_admission(tmp_path: Path):
    manager = broker(tmp_path)
    session = manager.create_benchmark_session(
        BenchmarkSessionCreate(
            client_request_id="h3-baseline-1",
            workload=WorkloadRef(id="creative.h3.t2va", revision=1),
            shape=h3_request().shape,
            maximum_duration_seconds=600,
        )
    )
    request = session["request"]
    assert request["state"] == "READY"
    assert request["priority_class"] == "benchmark"
    assert request["allocation"]["fencing_token"] > 0
    assert session["measurement_contract"]["required_telemetry_confidence"] == "verified"


def test_source_job_rejects_prompts_and_secrets():
    with pytest.raises(ValueError, match="unsupported keys"):
        ResourceRequestCreate(
            client_id="unsafe-client",
            client_request_id="unsafe-request",
            source_job={"kind": "video", "id": "1", "prompt": "do not persist me"},
            workload=WorkloadRef(id="creative.h3.t2va", revision=1),
            shape=h3_request().shape,
        )
