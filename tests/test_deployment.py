from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from llm_manager import deployment


def test_source_deployment_assets_pass_doctor_and_bootstrap(tmp_path: Path):
    source_root = Path(__file__).resolve().parents[1]
    result = deployment.doctor(source_root)
    assert result["ok"] is True, result["errors"]

    home = tmp_path / "home"
    config_dir = tmp_path / "etc"
    web_dir = tmp_path / "www"
    systemd_dir = tmp_path / "systemd"
    sudoers_dir = tmp_path / "sudoers"
    run_dir = tmp_path / "run"
    bootstrapped = deployment.bootstrap(source_root, home, config_dir, web_dir, systemd_dir, sudoers_dir, run_dir)
    assert bootstrapped["ok"] is True
    assert (config_dir / "provider_models.json").exists()
    assert (config_dir / "resource_registry.json").exists()
    assert (web_dir / "index.html").exists()
    assert (home / "run/state").is_dir()
    assert (home / "secrets").stat().st_mode & 0o777 == 0o700
    assert (systemd_dir / "llm-manager-api.service").exists()
    assert (systemd_dir / "llm-dual.service").exists()
    assert (sudoers_dir / "llm-manager").stat().st_mode & 0o777 == 0o440
    assert (run_dir / "engine_launcher.py").stat().st_mode & 0o777 == 0o755
    assert (run_dir / "launch_llamacpp.py").stat().st_mode & 0o777 == 0o755
    assert (run_dir / "launch_sillytavern.py").stat().st_mode & 0o777 == 0o755
    assert (config_dir / "backend-pins.json").exists()
    assert (config_dir / "component_registry.json").exists()
    assert (systemd_dir / "llm-sillytavern.service").exists()
    assert (systemd_dir / "llm-openclaw.service").exists()
    assert (systemd_dir / "llm-tgw-webui.service").exists()

    (web_dir / "index.html").write_text("operator-owned")
    second = deployment.bootstrap(source_root, home, config_dir, web_dir, systemd_dir, sudoers_dir, run_dir)
    assert str(config_dir / "provider_models.json") in second["skipped_existing"]
    assert (web_dir / "index.html").read_text() == "operator-owned"


def test_bootstrap_can_assign_runtime_and_config_ownership(
    tmp_path: Path, monkeypatch,
):
    source_root = Path(__file__).resolve().parents[1]
    ownership_calls: list[tuple[Path, int, int]] = []
    monkeypatch.setattr(
        deployment.pwd,
        "getpwnam",
        lambda name: SimpleNamespace(pw_uid=1234, pw_gid=5678) if name == "llm-manager" else None,
    )
    monkeypatch.setattr(
        deployment.os,
        "chown",
        lambda path, uid, gid: ownership_calls.append((Path(path), uid, gid)),
    )
    home = tmp_path / "home"
    config = tmp_path / "etc"
    result = deployment.bootstrap(
        source_root,
        home,
        config,
        tmp_path / "web",
        None,
        None,
        None,
        "llm-manager",
    )
    assert result["ok"] is True
    assert (home, 1234, 5678) in ownership_calls
    assert (config, 0, 5678) in ownership_calls
    assert os.stat(config).st_mode & 0o777 == 0o770
    assert os.stat(config / "provider_models.json").st_mode & 0o777 == 0o660
    assert os.stat(config / "component_registry.json").st_mode & 0o777 == 0o640


def test_lite_clean_host_bootstrap_and_startup(tmp_path: Path):
    source = Path(__file__).resolve().parents[1]
    assert deployment.doctor_lite(source)["ok"]
    home, config, web = tmp_path / "home", tmp_path / "config", tmp_path / "web"
    units, sudoers, engines = tmp_path / "units", tmp_path / "sudoers", tmp_path / "absent-engines"
    result = deployment.bootstrap(source, home, config, web, units, sudoers, tmp_path / "launchers", profile="lite")
    assert result["ok"]
    assert (units / "llm-manager-lite.service").is_file()
    assert not sudoers.exists()
    assert not engines.exists()
    assert not (tmp_path / "launchers").exists()
    assert not (home / "openclaw").exists()
    script = """
from fastapi.testclient import TestClient
from llm_manager import server
with TestClient(server.app) as client:
    assert client.get('/capabilities').json()['mode'] == 'lite'
    assert client.get('/health').status_code == 200
    assert client.get('/models').status_code == 404
"""
    env = {**os.environ, "LLM_MANAGER_MODE": "lite", "LLM_MANAGER_HOME": str(home),
           "LLM_MANAGER_CONFIG_DIR": str(config), "LLM_MANAGER_ENGINES_ROOT": str(engines),
           "LLM_MANAGER_GLOBAL_ENV_PATH": str(home / "no-global.env"),
           "EVAL_WORKER_AUTOSTART": "false", "EVAL_SCHEDULER_AUTOSTART": "false"}
    proc = subprocess.run([sys.executable, "-c", script], cwd=source, env=env, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert not engines.exists()


def test_installed_assets_use_virtualenv_data_directory(tmp_path: Path, monkeypatch):
    asset_root = tmp_path / "venv" / "share" / "llm-manager"
    asset_root.mkdir(parents=True)
    monkeypatch.setattr(deployment, "__file__", str(tmp_path / "site-packages" / "llm_manager" / "deployment.py"))
    monkeypatch.setattr(deployment.sysconfig, "get_path", lambda name: str(tmp_path / "venv"))
    assert deployment.default_asset_root() == asset_root
