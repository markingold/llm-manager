from __future__ import annotations

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from llm_manager import server
from llm_manager.evaluation.schemas import LocalEvalRequest
from llm_manager.router.contracts import RouterChatRequest, RouterEmbedRequest


@pytest.fixture
def lite(monkeypatch):
    monkeypatch.setattr(server, "LLM_MANAGER_MODE", "lite")


def test_lite_capabilities_and_local_routes_are_blocked(lite):
    client = TestClient(server.app)
    data = client.get("/capabilities").json()
    assert data["mode"] == "lite"
    assert data["features"]["remote_routing"] is True
    assert data["features"]["local_models"] is False
    for method, path in [("GET", "/resources/status"), ("GET", "/engines/status"),
                         ("POST", "/switch"), ("POST", "/jobs"), ("GET", "/models")]:
        response = client.request(method, path)
        assert response.status_code == 404
        assert response.json()["detail"]["code"] == "FEATURE_DISABLED_IN_LITE_MODE"


def test_lite_chain_excludes_local_and_keeps_paid_constraints(lite):
    req = RouterChatRequest(messages=[{"role": "user", "content": "hello"}],
                            provider_preferences={"free_only": True})
    result = server._candidate_chain_resolution("local_first", req, server.DEFAULT_PROVIDER_POLICIES)
    assert result["filtered_chain"] == ["openrouter.free"]
    req = RouterEmbedRequest(input="hello", provider_preferences={"free_only": True})
    with pytest.raises(HTTPException) as exc:
        server._candidate_chain_resolution("local_first", req, server.DEFAULT_PROVIDER_POLICIES)
    assert exc.value.detail["code"] == "NO_ELIGIBLE_REMOTE_LANE"


def test_lite_rejects_strict_local_and_local_evaluations(lite):
    req = RouterChatRequest(messages=[{"role": "user", "content": "hi"}],
                            provider_preferences={"strategy": "strict_provider", "preferred_provider": "local"})
    with pytest.raises(HTTPException) as exc:
        server._candidate_chain_resolution("strict_provider", req, server.DEFAULT_PROVIDER_POLICIES)
    assert exc.value.detail["code"] == "FEATURE_DISABLED_IN_LITE_MODE"
    request = LocalEvalRequest(suite_name="test", candidate_models=["local:chat:model"],
                               cases=[{"case_id": "1", "prompt": "test"}])
    with pytest.raises(HTTPException):
        server._enqueue_local_evaluation(request, "evaluation")
    with pytest.raises(HTTPException):
        server._run_local_evaluation(request)


def test_lite_readiness_does_not_probe_local_engines(lite, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("local engine was probed")
    monkeypatch.setattr(server, "_local_lane_availability", forbidden)
    models = {"local": {"slots": [{"id": "chat", "enabled": True}]},
              "openrouter": {"free": [{"enabled": True, "capabilities": ["chat", "completions"]}]}}
    result = server._readiness_snapshot({"OPENROUTER_API_KEY": "present"}, models, {"defaults": {}})
    assert result["ok"] is True
    assert result["lanes"] == {}
    assert result["capabilities"]["embeddings"]["available"] is False


def test_lite_lifespan_does_not_start_local_subsystems(lite, monkeypatch):
    monkeypatch.setattr(server, "_startup_runtime_reconciliation", lambda: None)
    def forbidden(*args, **kwargs):
        raise AssertionError("local subsystem was started")
    for name in ("_resource_broker", "_component_registry", "_component_job_runner", "start_companion_version_checks"):
        monkeypatch.setattr(server, name, forbidden)
    with TestClient(server.app) as client:
        assert client.get("/capabilities").json()["mode"] == "lite"


def test_lite_scheduler_is_opt_in(lite, monkeypatch):
    monkeypatch.delenv("EVAL_SCHEDULER_AUTOSTART", raising=False)
    monkeypatch.setenv("EVAL_WORKER_AUTOSTART", "false")
    monkeypatch.setattr(server, "_runtime_store", lambda: type("Store", (), {"schema_version": lambda self: 1})())
    monkeypatch.setattr(server, "_recover_evaluation_jobs", lambda: None)
    started = []
    monkeypatch.setattr(server, "_ensure_evaluation_scheduler_started", lambda: started.append(True))
    server._startup_runtime_reconciliation()
    assert not started
    monkeypatch.setenv("EVAL_SCHEDULER_AUTOSTART", "true")
    server._startup_runtime_reconciliation()
    assert started == [True]


@pytest.mark.parametrize("dispatch", ["_dispatch_provider_chat", "_dispatch_provider_completions", "_dispatch_provider_embeddings"])
def test_lite_dispatch_rejects_local(lite, dispatch):
    with pytest.raises((HTTPException, RuntimeError)):
        getattr(server, dispatch)("local", {}, {})
