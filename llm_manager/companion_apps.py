"""Runtime and upstream-version metadata for standalone companion UIs."""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_ENGINES_ROOT = Path("/srv/2bananas/engines")
VERSION_CHECK_INTERVAL_SECONDS = max(
    300,
    int(os.getenv("COMPANION_VERSION_CHECK_INTERVAL_SECONDS", str(6 * 60 * 60))),
)

COMPANION_APP_SPECS: dict[str, dict[str, str]] = {
    "tgw-webui": {
        "label": "TextGen WebUI",
        "root_env": "WEBUI_ROOT",
        "default_directory": "text-generation-webui",
        "entrypoint": "server.py",
        "repository": "https://github.com/oobabooga/text-generation-webui.git",
        "branch_env": "TGW_UPDATE_BRANCH",
        "default_branch": "main",
    },
    "sillytavern": {
        "label": "SillyTavern",
        "root_env": "SILLYTAVERN_ROOT",
        "default_directory": "SillyTavern",
        "entrypoint": "server.js",
        "repository": "https://github.com/SillyTavern/SillyTavern.git",
        "branch_env": "SILLYTAVERN_UPDATE_BRANCH",
        "default_branch": "release",
    },
}

_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
_VERSION_CACHE: dict[str, dict[str, Any]] = {}
_VERSION_CACHE_LOCK = threading.Lock()
_VERSION_CHECK_LOCK = threading.Lock()
_VERSION_CHECK_STOP = threading.Event()
_VERSION_CHECK_THREAD: threading.Thread | None = None


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _run(command: list[str], timeout: int = 10) -> tuple[bool, str, str | None]:
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except Exception as exc:
        return False, "", str(exc)
    output = (result.stdout or "").strip()
    if result.returncode != 0:
        return False, output, (result.stderr or output or f"exit {result.returncode}")[-500:]
    return True, output, None


def _spec(name: str, env: dict[str, str] | None = None) -> dict[str, Any]:
    key = str(name or "").strip().lower()
    raw = COMPANION_APP_SPECS.get(key)
    if raw is None:
        raise KeyError(f"unknown companion app: {key}")
    source = dict(os.environ)
    if isinstance(env, dict):
        source.update({str(k): str(v) for k, v in env.items()})
    engines_root = Path(
        str(source.get("LLM_MANAGER_ENGINES_ROOT") or DEFAULT_ENGINES_ROOT)
    ).expanduser().resolve()
    root = Path(
        str(source.get(raw["root_env"]) or engines_root / raw["default_directory"])
    ).expanduser().resolve()
    branch = str(source.get(raw["branch_env"]) or raw["default_branch"]).strip()
    if not _BRANCH_RE.fullmatch(branch) or ".." in branch.split("/"):
        branch = raw["default_branch"]
    return {"name": key, **raw, "root": root, "branch": branch}


def _git_value(root: Path, *args: str) -> str | None:
    if not (root / ".git").exists():
        return None
    ok, output, _ = _run(["git", "-C", str(root), *args], timeout=5)
    return output.splitlines()[-1].strip() if ok and output else None


def _installed_version(root: Path) -> str | None:
    package_json = root / "package.json"
    if package_json.is_file():
        try:
            payload = json.loads(package_json.read_text(encoding="utf-8"))
            version = str(payload.get("version") or "").strip()
            if version:
                return version
        except Exception:
            pass
    return _git_value(root, "describe", "--tags", "--always")


def _local_version_state(spec: dict[str, Any]) -> dict[str, Any]:
    root = Path(spec["root"])
    installed = root.is_dir() and (root / str(spec["entrypoint"])).is_file()
    revision = _git_value(root, "rev-parse", "HEAD") if installed else None
    dirty_output = _git_value(root, "status", "--porcelain") if installed else None
    return {
        "installed": installed,
        "root": str(root),
        "installed_version": _installed_version(root) if installed else None,
        "installed_revision": revision,
        "dirty": bool(dirty_output),
    }


def _remote_revision(spec: dict[str, Any]) -> tuple[str | None, str | None]:
    ref = f"refs/heads/{spec['branch']}"
    ok, output, error = _run(
        ["git", "ls-remote", "--heads", str(spec["repository"]), ref],
        timeout=20,
    )
    if not ok:
        return None, error or "upstream query failed"
    for line in output.splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[1] == ref:
            return fields[0], None
    return None, f"upstream branch not found: {spec['branch']}"


def refresh_companion_versions(env: dict[str, str] | None = None) -> dict[str, dict[str, Any]]:
    """Query official remotes once and atomically replace the shared cache."""
    checked_at = _utc_now()
    refreshed: dict[str, dict[str, Any]] = {}
    with _VERSION_CHECK_LOCK:
        for name in COMPANION_APP_SPECS:
            spec = _spec(name, env)
            try:
                latest_revision, error = _remote_revision(spec)
            except Exception as exc:
                latest_revision, error = None, str(exc)
            refreshed[name] = {
                "repository": spec["repository"],
                "branch": spec["branch"],
                "latest_revision": latest_revision,
                "checked_at": checked_at,
                "check_error": error,
            }
        with _VERSION_CACHE_LOCK:
            _VERSION_CACHE.clear()
            _VERSION_CACHE.update(refreshed)
    return {name: dict(row) for name, row in refreshed.items()}


def companion_app_version_state(name: str, env: dict[str, str] | None = None) -> dict[str, Any]:
    spec = _spec(name, env)
    local = _local_version_state(spec)
    with _VERSION_CACHE_LOCK:
        remote = dict(_VERSION_CACHE.get(spec["name"], {}))
    installed_revision = local.get("installed_revision")
    latest_revision = remote.get("latest_revision")
    if not local["installed"]:
        status = "not_installed"
        up_to_date = False
    elif remote.get("check_error"):
        status = "check_failed"
        up_to_date = None
    elif not remote.get("checked_at"):
        status = "checking"
        up_to_date = None
    elif not installed_revision:
        status = "unmanaged_install"
        up_to_date = None
    elif installed_revision == latest_revision:
        status = "current"
        up_to_date = True
    else:
        status = "update_available"
        up_to_date = False
    return {
        "label": spec["label"],
        **local,
        "repository": spec["repository"],
        "branch": spec["branch"],
        "latest_revision": latest_revision,
        "checked_at": remote.get("checked_at"),
        "check_error": remote.get("check_error"),
        "status": status,
        "up_to_date": up_to_date,
    }


def companion_versions_snapshot(env: dict[str, str] | None = None) -> dict[str, dict[str, Any]]:
    return {name: companion_app_version_state(name, env) for name in COMPANION_APP_SPECS}


def _version_check_loop() -> None:
    while not _VERSION_CHECK_STOP.is_set():
        refresh_companion_versions()
        _VERSION_CHECK_STOP.wait(VERSION_CHECK_INTERVAL_SECONDS)


def start_companion_version_checks() -> None:
    global _VERSION_CHECK_THREAD
    if _VERSION_CHECK_THREAD is not None and _VERSION_CHECK_THREAD.is_alive():
        return
    _VERSION_CHECK_STOP.clear()
    _VERSION_CHECK_THREAD = threading.Thread(
        target=_version_check_loop,
        daemon=True,
        name="companion-version-check",
    )
    _VERSION_CHECK_THREAD.start()


def stop_companion_version_checks() -> None:
    _VERSION_CHECK_STOP.set()
