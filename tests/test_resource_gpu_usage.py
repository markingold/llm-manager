from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from llm_manager.resources.activity import ACTIVITY
from llm_manager.resources.api import build_resource_router
from llm_manager.resources.broker import ResourceBroker
from llm_manager.resources.lifecycle import RuntimeProbe, SystemdState
from llm_manager.resources.telemetry import NvidiaSmiProvider, TelemetryCollector

REGISTRY = Path(__file__).resolve().parents[1] / "config/resource_registry.json"
GPU_ROW = "0, GPU-test, 0000:01:00.0, NVIDIA Test, 24000, 9000, 15000, 0, 40, 80"


def test_process_parser_keeps_unavailable_memory_and_recovers_linux_identity(monkeypatch):
    monkeypatch.setattr(NvidiaSmiProvider, "_process_details", lambda pid: {
        "process_name": "llama-server", "unit_name": "llm-a.service",
    })
    rows = NvidiaSmiProvider._parse_processes(
        "GPU-test, 123, [Not Found], [N/A]\n"
        'GPU-other, 456, "process, with comma", 1024\n'
        "GPU-test, 123, [Not Found], [N/A]\n"
        "GPU-test, invalid, ignored, 10\n"
    )
    assert len(rows) == 2
    assert rows[0] == {
        "gpu_uuid": "GPU-test", "pid": 123, "process_name": "llama-server",
        "unit_name": "llm-a.service", "used_memory_mib": None,
    }
    assert rows[1]["used_memory_mib"] == 1024


def test_process_query_failure_does_not_disable_gpu_capacity(monkeypatch):
    provider = NvidiaSmiProvider()
    process_queries = []

    def query(selector, device=None):
        if selector.startswith("--query-gpu="):
            return GPU_ROW, "", 0
        process_queries.append(selector)
        raise TimeoutError("process query timed out")

    monkeypatch.setattr(provider, "_query", query)
    collector = TelemetryCollector(lambda: [{"id": "gpu0", "kind": "cuda", "physical_index": 0}], provider=provider)
    snapshot = collector.snapshot()
    row = snapshot["devices"][0]
    assert row["schedulable"] is True
    assert row["used_memory_mib"] == 9000
    assert row["process_telemetry_status"] == "unavailable"
    assert "timed out" in row["process_telemetry_error"]
    assert collector.snapshot(force=True)["devices"][0]["schedulable"] is True
    assert len(process_queries) == 1  # Back off failed process probes independently.


def test_processes_are_matched_by_gpu_uuid_and_marked_stale(monkeypatch):
    provider = NvidiaSmiProvider()
    monkeypatch.setattr(provider, "_query", lambda query, selector=None: (
        GPU_ROW if query.startswith("--query-gpu=") else
        "GPU-test, 123, python, N/A\nGPU-other, 456, llama-server, 2048", "", 0
    ))
    monkeypatch.setattr(provider, "_process_details", lambda pid: {})
    collector = TelemetryCollector(lambda: [{"id": "gpu0", "kind": "cuda", "physical_index": 0}], provider=provider)
    row = collector.snapshot()["devices"][0]
    assert [process["pid"] for process in row["processes"]] == [123]
    assert row["process_telemetry_status"] == "partial"
    stale = collector._stale_snapshot("probe_in_progress")
    assert stale["devices"][0]["process_telemetry_status"] == "stale"
    assert stale["devices"][0]["schedulable"] is False


@pytest.fixture
def managed_runtime(tmp_path, monkeypatch):
    ACTIVITY.reset()
    manager = ResourceBroker(tmp_path / "resources.db", REGISTRY)
    manager.store.update_control(True, expected_version=1, actor="test", reason="test")
    for row in manager.store.list_runtimes():
        manager.store.update_runtime(row["runtime_id"], observed_state="stopped", desired_state="on-demand")
    manager.store.update_runtime("llm-chat", observed_state="ready", desired_state="ready", model_identity="test-model", accepting_work=True)
    monkeypatch.setattr(manager.telemetry, "snapshot", lambda **kwargs: {"devices": []})
    monkeypatch.setattr(manager.lifecycle, "_systemd_state", lambda unit: SystemdState(True, 123, "active", "running"))
    monkeypatch.setattr(manager.lifecycle, "_wait_systemd_inactive", lambda *args, **kwargs: True)
    monkeypatch.setattr(manager.lifecycle, "probe_instance", lambda definition, instance: RuntimeProbe(False, instance.get("endpoint"), None, None))
    actions = []
    monkeypatch.setattr(manager.lifecycle, "_systemctl", lambda definition, unit, action: actions.append((unit, action)))
    app = FastAPI()
    app.include_router(build_resource_router(lambda: manager))
    yield manager, TestClient(app), actions
    manager.stop()
    ACTIVITY.reset()


def test_manual_unload_stops_exact_unit_and_survives_discovery_and_restart(managed_runtime):
    manager, client, actions = managed_runtime
    response = client.post("/resources/runtimes/llm-chat/unload")
    assert response.status_code == 200, response.text
    assert actions == [("llm-a.service", "stop")]
    row = response.json()["runtime"]
    assert row["desired_state"] == row["observed_state"] == "stopped"
    assert row["model_identity"] is None
    manager.discover_runtimes()
    assert manager.store.get_runtime("llm-chat")["desired_state"] == "stopped"
    assert manager._restore_desired(pending_count=0) == []
    reopened = ResourceBroker(manager.store.path, REGISTRY)
    assert reopened.store.get_runtime("llm-chat")["desired_state"] == "stopped"
    assert manager.store.list_events()[0]["event_type"] == "runtime_unloaded"


@pytest.mark.parametrize("changes", [{"pinned": True}, {"preemptible": False}, {"in_flight": 1}, {"observed_state": "loading"}])
def test_unload_rejects_protected_or_busy_runtime(managed_runtime, changes):
    manager, client, actions = managed_runtime
    manager.store.update_runtime("llm-chat", **changes)
    response = client.post("/resources/runtimes/llm-chat/unload")
    assert response.status_code == 409
    assert actions == []


def test_unload_rejects_active_and_quarantined_allocations(managed_runtime, monkeypatch):
    manager, client, actions = managed_runtime
    for state in ("RUNNING", "QUARANTINED"):
        monkeypatch.setattr(manager.store, "list_allocations", lambda **kwargs: [{"runtime_instance_id": "llm-chat", "state": state}])
        response = client.post("/resources/runtimes/llm-chat/unload")
        assert response.status_code == 409
    assert actions == []


def test_unload_rechecks_activity_and_restores_admission_after_refused_drain(managed_runtime, monkeypatch):
    manager, client, actions = managed_runtime
    monkeypatch.setattr(manager.lifecycle, "active_work", lambda runtime: (False, False))
    response = client.post("/resources/runtimes/llm-chat/unload")
    assert response.status_code == 409
    assert ACTIVITY.snapshot("http://127.0.0.1:8500")["accepting"] is True
    assert manager.store.get_runtime("llm-chat")["desired_state"] == "ready"
    assert actions == []


def test_unload_rejects_requests_tracked_after_last_discovery(managed_runtime):
    manager, client, actions = managed_runtime
    with ACTIVITY.track("http://127.0.0.1:8500"):
        assert client.post("/resources/runtimes/llm-chat/unload").status_code == 409
    assert actions == []


def test_unload_fails_closed_when_unit_does_not_stop(managed_runtime, monkeypatch):
    manager, client, actions = managed_runtime
    monkeypatch.setattr(manager.lifecycle, "_wait_systemd_inactive", lambda *args, **kwargs: False)
    response = client.post("/resources/runtimes/llm-chat/unload")
    assert response.status_code == 409
    assert "did not stop" in response.text
    row = manager.store.get_runtime("llm-chat")
    assert row["observed_state"] == "unknown"
    assert row["desired_state"] == "stopped"
    assert row["model_identity"] == "test-model"
    assert not row["accepting_work"]


def test_disabled_and_unknown_runtime_unload_never_call_adapter(managed_runtime):
    manager, client, actions = managed_runtime
    assert client.post("/resources/runtimes/not-a-runtime/unload").status_code == 404
    manager.store.update_control(False, expected_version=2, actor="test", reason="test")
    response = client.post("/resources/runtimes/llm-chat/unload")
    assert response.status_code == 503
    assert actions == []


def test_topology_attributes_only_exact_registered_service(managed_runtime, monkeypatch):
    manager, client, actions = managed_runtime
    monkeypatch.setattr(manager, "refresh_runtime_discovery", lambda **kwargs: None)
    monkeypatch.setattr(manager.telemetry, "snapshot", lambda **kwargs: {"devices": [{
        "device_id": "cuda:physical:0",
        "processes": [
            {"pid": 123, "process_name": "llama-server", "unit_name": "llm-a.service", "used_memory_mib": 4096},
            {"pid": 456, "process_name": "python", "unit_name": "unmanaged.service", "used_memory_mib": None},
        ],
    }]})
    topology = client.get("/resources/topology").json()
    processes = topology["devices"][0]["processes"]
    assert processes[0]["runtime_id"] == "llm-chat"
    assert processes[0]["model_identity"] == "test-model"
    assert processes[1]["runtime_id"] is None
    assert processes[1]["used_memory_mib"] is None
    runtime = next(row for row in topology["runtimes"] if row["runtime_id"] == "llm-chat")
    assert runtime["can_unload"] is True
    assert actions == []
