from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from llm_manager import companion_apps, server


def _git(*args: str, cwd: Path) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _checkout(root: Path, entrypoint: str, version: str | None = None) -> str:
    root.mkdir(parents=True)
    (root / entrypoint).write_text("// entrypoint\n", encoding="utf-8")
    if version:
        (root / "package.json").write_text(json.dumps({"version": version}), encoding="utf-8")
    _git("init", "-q", cwd=root)
    _git("config", "user.email", "test@example.test", cwd=root)
    _git("config", "user.name", "Test", cwd=root)
    _git("add", ".", cwd=root)
    _git("commit", "-qm", "initial", cwd=root)
    return _git("rev-parse", "HEAD", cwd=root)


def test_companion_version_checks_report_current_updates_and_dirty_worktrees(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    tgw = tmp_path / "text-generation-webui"
    silly = tmp_path / "SillyTavern"
    tgw_head = _checkout(tgw, "server.py")
    silly_head = _checkout(silly, "server.js", version="1.2.3")
    env = {
        "LLM_MANAGER_ENGINES_ROOT": str(tmp_path),
        "WEBUI_ROOT": str(tgw),
        "SILLYTAVERN_ROOT": str(silly),
    }
    remote_heads = {"tgw-webui": tgw_head, "sillytavern": silly_head}
    monkeypatch.setattr(
        companion_apps,
        "_remote_revision",
        lambda spec: (remote_heads[spec["name"]], None),
    )

    companion_apps.refresh_companion_versions(env)
    tgw_state = companion_apps.companion_app_version_state("tgw-webui", env)
    silly_state = companion_apps.companion_app_version_state("sillytavern", env)
    assert tgw_state["status"] == "current"
    assert tgw_state["up_to_date"] is True
    assert silly_state["status"] == "current"
    assert silly_state["installed_version"] == "1.2.3"

    (tgw / "server.py").write_text("// local customization\n", encoding="utf-8")
    assert companion_apps.companion_app_version_state("tgw-webui", env)["dirty"] is True

    remote_heads["sillytavern"] = "f" * 40
    companion_apps.refresh_companion_versions(env)
    assert companion_apps.companion_app_version_state("sillytavern", env)["status"] == "update_available"


def test_sillytavern_state_keeps_service_and_version_status_separate(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(server, "_systemctl_show", lambda _unit: {"ActiveState": "active"})
    monkeypatch.setattr(server, "_is_listening", lambda port: port == 8123)
    monkeypatch.setattr(
        server,
        "companion_app_version_state",
        lambda name, _env: {"status": "current", "label": name},
    )
    state = server._sillytavern_state(
        {
            "SILLYTAVERN_PORT": "8123",
            "SILLYTAVERN_BIND_HOST": "127.0.0.1",
            "SILLYTAVERN_PUBLIC_URL": "https://st.example.test/",
        }
    )
    assert state["active"] is True
    assert state["listening"] is True
    assert state["launch_url"] == "https://st.example.test/"
    assert state["version"]["status"] == "current"


def test_sillytavern_launcher_uses_explicit_safe_network_arguments(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    path = Path(__file__).resolve().parents[1] / "run" / "launch_sillytavern.py"
    spec = importlib.util.spec_from_file_location("launch_sillytavern_test", path)
    assert spec and spec.loader
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)

    root = tmp_path / "SillyTavern"
    root.mkdir()
    (root / "server.js").write_text("// server\n", encoding="utf-8")
    monkeypatch.setenv("LLM_MANAGER_ENGINES_ROOT", str(tmp_path))
    monkeypatch.setenv("SILLYTAVERN_NODE_BIN", sys.executable)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "launch_sillytavern.py",
            "--root",
            str(root),
            "--port",
            "8123",
            "--bind-host",
            "127.0.0.1",
        ],
    )
    captured: dict[str, object] = {}

    def fake_execv(executable: str, command: list[str]):
        captured["executable"] = executable
        captured["command"] = command
        raise RuntimeError("exec captured")

    monkeypatch.setattr(launcher.os, "execv", fake_execv)
    with pytest.raises(RuntimeError, match="exec captured"):
        launcher.main()
    command = captured["command"]
    assert isinstance(command, list)
    assert command[command.index("--listen") + 1] == "false"
    assert command[command.index("--browserLaunchEnabled") + 1] == "false"
    assert command[command.index("--port") + 1] == "8123"


def test_sillytavern_service_uses_release_checkout_and_bounded_supervision():
    root = Path(__file__).resolve().parents[1]
    content = (root / "deploy/systemd/host/llm-sillytavern.service").read_text()
    assert "WorkingDirectory=/srv/2bananas/engines/SillyTavern" in content
    assert "run/launch_sillytavern.py" in content
    assert "Restart=on-failure" in content
    assert "RestartPreventExitStatus=78" in content


def test_openclaw_state_and_service_are_loopback_and_token_config_ready(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(server, "_systemctl_show", lambda _unit: {"ActiveState": "active"})
    monkeypatch.setattr(server, "_is_listening", lambda port: port == 18789)
    state = server._openclaw_state(
        {
            "OPENCLAW_PORT": "18789",
            "OPENCLAW_BIND_HOST": "127.0.0.1",
            "OPENCLAW_PUBLIC_URL": "https://lab.example.test/openclaw/",
        }
    )
    assert state["active"] is True
    assert state["listening"] is True
    assert state["launch_url"] == "https://lab.example.test/openclaw/"

    root = Path(__file__).resolve().parents[1]
    content = (root / "deploy/systemd/host/llm-openclaw.service").read_text()
    assert "--bind loopback" in content
    assert "OPENCLAW_CONFIG_PATH=/srv/2bananas/engines/openclaw-data/openclaw.json" in content
    assert "Restart=on-failure" in content
    assert "NoNewPrivileges=true" in content

    apache = (root / "deploy/apache/openclaw-lab-ssl.conf").read_text()
    assert "RewriteCond %{HTTP:Upgrade} =websocket [NC]" in apache
    assert "RewriteRule ^/openclaw$ ws://127.0.0.1:18789/openclaw/ [P,L]" in apache
    assert "RedirectMatch 307 ^/openclaw$ /openclaw/" in apache
