from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from llm_manager import server
from llm_manager.component_jobs import ComponentJobStore, ManagedJobError, ManagedJobRunner
from llm_manager.component_registry import ComponentRegistry, ComponentRegistryError, load_component_document
from llm_manager.runtime_store import SQLiteRuntimeStore

ROOT = Path(__file__).resolve().parents[1]


def test_component_catalog_is_versioned_and_uses_immutable_git_pins():
    document = load_component_document(ROOT / "config/component_registry.json")
    assert document["schema_version"] == 1
    for component in document["components"]:
        installer = component.get("installer") or {}
        if installer.get("repository"):
            assert len(installer["revision"]) == 40


def test_component_catalog_rejects_movable_git_revision(tmp_path: Path):
    document = json.loads((ROOT / "config/component_registry.json").read_text())
    component = next(row for row in document["components"] if row["id"] == "llamacpp")
    component["installer"]["revision"] = "main"
    path = tmp_path / "components.json"
    path.write_text(json.dumps(document))
    with pytest.raises(ComponentRegistryError, match="immutable Git revision"):
        load_component_document(path)


def test_uninstalled_components_fail_closed(tmp_path: Path):
    registry = ComponentRegistry(ROOT / "config/component_registry.json", engines_root=tmp_path / "engines")
    snapshot = registry.refresh()
    assert snapshot["components"]["sillytavern"]["state"] == "not_installed"
    assert "sillytavern" not in snapshot["available"]["companions"]


def test_models_only_advertise_lanes_served_by_available_backends(monkeypatch: pytest.MonkeyPatch):
    gguf = server.MODELS_DIR / "gguf-chat"
    gguf.mkdir()
    (gguf / "model.gguf").write_bytes(b"GGUF")
    monkeypatch.setattr(
        server,
        "_component_snapshot",
        lambda **_: {"available": {"backends": []}, "components": {}, "refreshing": False},
    )
    assert server.models()["chat"] == []


def test_managed_installer_never_overwrites_existing_component(tmp_path: Path):
    engines = tmp_path / "engines"
    (engines / "SillyTavern").mkdir(parents=True)
    registry = ComponentRegistry(ROOT / "config/component_registry.json", engines_root=engines)
    runner = ManagedJobRunner(
        tmp_path / "runtime.db", registry, models_dir=tmp_path / "models", logs_dir=tmp_path / "logs"
    )
    with pytest.raises(ManagedJobError, match="never overwrite"):
        runner.install_component("sillytavern")


def test_managed_download_validates_revision_and_destination(tmp_path: Path):
    registry = ComponentRegistry(ROOT / "config/component_registry.json", engines_root=tmp_path / "engines")
    runner = ManagedJobRunner(
        tmp_path / "runtime.db", registry, models_dir=tmp_path / "models", logs_dir=tmp_path / "logs"
    )
    with pytest.raises(ManagedJobError, match="40-character"):
        runner.download_model(repo_id="owner/model", revision="main", local_name="model")
    with pytest.raises(ManagedJobError, match="safe directory"):
        runner.download_model(repo_id="owner/model", revision="a" * 40, local_name="../escape")


def test_active_managed_jobs_are_marked_interrupted_after_restart(tmp_path: Path):
    runtime = SQLiteRuntimeStore(tmp_path / "runtime.db")
    store = ComponentJobStore(runtime)
    job = store.create(
        job_kind="component_install",
        target_id="sillytavern",
        payload={"component_id": "sillytavern"},
        log_path=tmp_path / "job.log",
    )
    store.update(job["job_id"], status="running", stage="installing", pid=12345)
    assert store.recover_interrupted() == 1
    recovered = store.get(job["job_id"])
    assert recovered["status"] == "interrupted"
    assert recovered["finished_at"]


def test_component_install_endpoint_requires_explicit_acknowledgement():
    client = TestClient(server.app)
    response = client.post("/components/sillytavern/install", json={})
    assert response.status_code == 422
    assert "acknowledge_unattended_install" in response.text
