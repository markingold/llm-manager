"""Versioned component catalog, cached installation probes, and availability views."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from typing import Any

COMPONENT_SCHEMA_VERSION = 1
SOURCE_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENGINES_ROOT = Path("/srv/2bananas/engines")
COMPONENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
IMMUTABLE_GIT_REVISION_RE = re.compile(r"^[0-9a-f]{40}$")
COMPONENT_CATEGORIES = {
    "prerequisite",
    "inference_backend",
    "companion_app",
    "toolchain",
    "external_runtime",
}
INSTALLER_KINDS = {"llamacpp", "git-node", "git-python", "python-package"}
SAFE_PACKAGE_RE = re.compile(r"^[A-Za-z0-9_.-]+==[A-Za-z0-9_.+-]+$")


class ComponentRegistryError(ValueError):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def default_component_registry_path(env: dict[str, str] | None = None) -> Path:
    source = env if isinstance(env, dict) else os.environ
    configured = str(source.get("LLM_MANAGER_COMPONENT_REGISTRY") or "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    config_dir = str(source.get("LLM_MANAGER_CONFIG_DIR") or "").strip()
    if config_dir:
        return (Path(config_dir).expanduser() / "component_registry.json").resolve()
    source_path = SOURCE_ROOT / "config" / "component_registry.json"
    if source_path.is_file():
        return source_path.resolve()
    try:
        return Path(
            distribution("llm-manager").locate_file("share/llm-manager/config/component_registry.json")
        ).resolve()
    except PackageNotFoundError:
        return source_path.resolve()


def _read_document(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ComponentRegistryError(f"component registry could not be read: {exc}") from exc
    if not isinstance(payload, dict):
        raise ComponentRegistryError("component registry must be a JSON object")
    return payload


def validate_component_document(document: dict[str, Any]) -> dict[str, Any]:
    if int(document.get("schema_version") or 0) != COMPONENT_SCHEMA_VERSION:
        raise ComponentRegistryError(
            f"component registry schema must be {COMPONENT_SCHEMA_VERSION}"
        )
    rows = document.get("components")
    if not isinstance(rows, list) or not rows:
        raise ComponentRegistryError("component registry components must be a non-empty list")
    seen: set[str] = set()
    backend_names: set[str] = set()
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ComponentRegistryError(f"components[{index}] must be an object")
        component_id = str(row.get("id") or "")
        if not COMPONENT_ID_RE.fullmatch(component_id) or component_id in seen:
            raise ComponentRegistryError(f"invalid or duplicate component id: {component_id!r}")
        seen.add(component_id)
        if row.get("category") not in COMPONENT_CATEGORIES:
            raise ComponentRegistryError(f"component {component_id} has an invalid category")
        if not isinstance(row.get("probe"), dict) or not str(row["probe"].get("kind") or ""):
            raise ComponentRegistryError(f"component {component_id} requires a probe")
        backend = row.get("backend")
        if backend is not None:
            if not isinstance(backend, dict):
                raise ComponentRegistryError(f"component {component_id} backend must be an object")
            backend_name = str(backend.get("name") or "")
            if not COMPONENT_ID_RE.fullmatch(backend_name) or backend_name in backend_names:
                raise ComponentRegistryError(f"invalid or duplicate backend name: {backend_name!r}")
            backend_names.add(backend_name)
            if not str(backend.get("readiness_path") or "").startswith("/"):
                raise ComponentRegistryError(f"component {component_id} has an invalid readiness path")
            if not str(backend.get("launcher") or "") or Path(str(backend["launcher"])).name != str(backend["launcher"]):
                raise ComponentRegistryError(f"component {component_id} has an unsafe launcher")
            if not str(backend.get("served_model_id") or ""):
                raise ComponentRegistryError(f"component {component_id} requires a served-model identity rule")
            if not isinstance(backend.get("ui_features", []), list):
                raise ComponentRegistryError(f"component {component_id} ui_features must be a list")
        provides = row.get("provides")
        if provides is not None:
            if not isinstance(provides, dict) or any(
                not isinstance(provides.get(key, []), list)
                for key in ("backends", "companions", "tasks", "model_kinds", "tools")
            ):
                raise ComponentRegistryError(f"component {component_id} provides fields must be lists")
        if bool(row.get("installable")):
            installer = row.get("installer")
            if not isinstance(installer, dict):
                raise ComponentRegistryError(f"installable component {component_id} requires an installer")
            if installer.get("repository") and not IMMUTABLE_GIT_REVISION_RE.fullmatch(
                str(installer.get("revision") or "")
            ):
                raise ComponentRegistryError(
                    f"component {component_id} must pin a full immutable Git revision"
                )
            if str(installer.get("kind") or "") not in INSTALLER_KINDS:
                raise ComponentRegistryError(f"component {component_id} has an unsupported installer kind")
            repository = str(installer.get("repository") or "")
            if repository and not re.fullmatch(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\.git", repository):
                raise ComponentRegistryError(f"component {component_id} repository is not an approved GitHub HTTPS URL")
            package = str(installer.get("package") or "")
            if package and not SAFE_PACKAGE_RE.fullmatch(package):
                raise ComponentRegistryError(f"component {component_id} package must use an exact safe version pin")
            directory = str(installer.get("directory") or "")
            if not directory or Path(directory).name != directory or directory in {".", ".."}:
                raise ComponentRegistryError(f"component {component_id} has an unsafe install directory")
    for row in rows:
        requires = row.get("requires", [])
        if not isinstance(requires, list) or any(str(value) not in seen for value in requires):
            raise ComponentRegistryError(f"component {row['id']} has invalid prerequisite references")
    return document


def load_component_document(path: Path | None = None) -> dict[str, Any]:
    return validate_component_document(_read_document(path or default_component_registry_path()))


def backend_specs_from_component_registry(path: Path | None = None) -> dict[str, dict[str, Any]]:
    document = load_component_document(path)
    specs: dict[str, dict[str, Any]] = {}
    for component in document["components"]:
        backend = component.get("backend")
        if not isinstance(backend, dict):
            continue
        provides = component.get("provides") if isinstance(component.get("provides"), dict) else {}
        name = str(backend["name"])
        specs[name] = {
            "label": str(component["label"]),
            "component_id": str(component["id"]),
            "model_kinds": tuple(str(value) for value in provides.get("model_kinds", [])),
            "tasks": tuple(str(value) for value in provides.get("tasks", [])),
            "readiness_path": str(backend.get("readiness_path") or "/v1/models"),
            "readiness_shape": str(backend.get("readiness_shape") or "openai_list"),
            "served_model_id": str(backend.get("served_model_id") or "model_directory"),
            "launcher": str(backend.get("launcher") or ""),
        }
    if not specs:
        raise ComponentRegistryError("component registry defines no inference backends")
    return specs


def _command_probe(spec: dict[str, Any]) -> dict[str, Any]:
    executable = next(
        (shutil.which(str(name)) for name in spec.get("names", []) if shutil.which(str(name))),
        None,
    )
    if not executable:
        return {"installed": False, "available": False, "detail": "command was not found"}
    version = None
    try:
        result = subprocess.run(
            [executable, *[str(value) for value in spec.get("version_args", [])]],
            capture_output=True,
            text=True,
            check=False,
            timeout=8,
        )
        output = (result.stdout or result.stderr or "").strip()
        version = output.splitlines()[0][:300] if output else None
        if result.returncode != 0:
            return {
                "installed": True,
                "available": False,
                "executable": executable,
                "version": version,
                "detail": f"version probe exited {result.returncode}",
            }
    except Exception as exc:
        return {"installed": True, "available": False, "executable": executable, "detail": str(exc)[:500]}
    minimum_major = spec.get("minimum_major")
    compatible = True
    if minimum_major is not None and version:
        match = re.search(r"(?:^|\D)(\d+)(?:\.\d+)", version)
        compatible = bool(match and int(match.group(1)) >= int(minimum_major))
    return {
        "installed": True,
        "available": compatible,
        "compatible": compatible,
        "executable": executable,
        "version": version,
        "detail": None if compatible else f"requires major version {minimum_major} or newer",
    }


def _git_revision(root: Path) -> str | None:
    if not (root / ".git").exists():
        return None
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except Exception:
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def _unit_configured(unit: str) -> bool:
    if not unit:
        return False
    try:
        result = subprocess.run(
            ["systemctl", "show", unit, "-p", "LoadState", "--value"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except Exception:
        return False
    return result.returncode == 0 and result.stdout.strip() == "loaded"


class ComponentRegistry:
    def __init__(
        self,
        path: Path | None = None,
        *,
        engines_root: Path | None = None,
        env: dict[str, str] | None = None,
        cache_seconds: float = 30.0,
    ):
        self.path = Path(path or default_component_registry_path(env)).resolve()
        self.document = load_component_document(self.path)
        self.env = dict(os.environ)
        if isinstance(env, dict):
            self.env.update({str(key): str(value) for key, value in env.items()})
        self.engines_root = Path(
            engines_root or self.env.get("LLM_MANAGER_ENGINES_ROOT") or DEFAULT_ENGINES_ROOT
        ).expanduser().resolve()
        self.env["LLM_MANAGER_ENGINES_ROOT"] = str(self.engines_root)
        self.cache_seconds = max(1.0, float(cache_seconds))
        self._cache: dict[str, dict[str, Any]] = {}
        self._cache_monotonic = 0.0
        self._lock = threading.RLock()
        self._refresh_thread: threading.Thread | None = None

    def component(self, component_id: str) -> dict[str, Any]:
        key = str(component_id or "").strip().lower()
        for row in self.document["components"]:
            if row["id"] == key:
                return dict(row)
        raise KeyError(key)

    def _root_for(self, component: dict[str, Any]) -> Path | None:
        probe = component["probe"]
        absolute_env = str(probe.get("absolute_env") or "")
        if absolute_env:
            return Path(
                str(self.env.get(absolute_env) or probe.get("default_absolute") or "")
            ).expanduser().resolve()
        directory = str(probe.get("directory") or component.get("installer", {}).get("directory") or "")
        return (self.engines_root / directory).resolve() if directory else None

    def _probe_component(self, component: dict[str, Any]) -> dict[str, Any]:
        probe = component["probe"]
        kind = str(probe["kind"])
        if kind == "command":
            runtime = _command_probe(probe)
        elif kind == "backend":
            try:
                from .backend_registry import probe_backend, public_backend_probe
            except ImportError:
                from backend_registry import probe_backend, public_backend_probe

            backend = public_backend_probe(probe_backend(str(probe["backend"]), env=self.env))
            runtime = {
                **backend,
                "installed": bool(backend.get("root") or backend.get("executable")),
                "available": bool(backend.get("available")),
                "compatible": bool(backend.get("revision_matches", True)),
            }
        elif kind == "python_module":
            module = str(probe.get("module") or "")
            root = self._root_for(component)
            local_commands = [
                str(candidate)
                for name in probe.get("commands", [])
                for candidate in (
                    root / "bin" / str(name) if root else Path("/__missing__"),
                    root / "venv/bin" / str(name) if root else Path("/__missing__"),
                )
                if candidate.is_file()
            ]
            command = next(
                iter(local_commands),
                None,
            ) or next(
                (shutil.which(str(name)) for name in probe.get("commands", []) if shutil.which(str(name))),
                None,
            )
            found = bool(module and importlib.util.find_spec(module)) or bool(command)
            runtime = {
                "installed": found,
                "available": found,
                "executable": command or sys.executable if found else None,
                "root": str(root) if root else None,
                "detail": None if found else f"Python module {module!r} and its CLI were not found",
            }
        elif kind == "directory":
            root = self._root_for(component)
            entrypoint = root / str(probe.get("entrypoint") or "") if root else None
            installed = bool(root and root.is_dir() and (not probe.get("entrypoint") or entrypoint.is_file()))
            unit = str(self.env.get(str(probe.get("unit_env") or "")) or probe.get("default_unit") or "")
            configured = _unit_configured(unit) if probe.get("unit_env") else installed
            runtime = {
                "installed": installed,
                "available": bool(installed and configured),
                "configured": configured,
                "root": str(root) if root else None,
                "unit": unit or None,
                "version": _git_revision(root) if root and installed else None,
                "detail": (
                    None
                    if installed and configured
                    else "component is installed but its service unit is not configured"
                    if installed
                    else "component entrypoint was not found"
                ),
            }
        else:
            runtime = {"installed": False, "available": False, "detail": f"unsupported probe kind: {kind}"}

        installed = bool(runtime.get("installed"))
        available = bool(runtime.get("available"))
        compatible = bool(runtime.get("compatible", True))
        if not installed:
            state = "not_installed"
        elif not compatible:
            state = "incompatible"
        elif available:
            state = "available"
        elif runtime.get("configured") is False:
            state = "installed_unconfigured"
        else:
            state = "broken"
        installer = component.get("installer") if isinstance(component.get("installer"), dict) else {}
        catalog_root = self._root_for(component)
        catalog_git_revision = _git_revision(catalog_root) if catalog_root and installer.get("repository") else None
        installed_revision = catalog_git_revision or (str(runtime.get("version") or "") or None)
        expected_revision = str(installer.get("revision") or "") or None
        package = str(installer.get("package") or "")
        expected_package_version = package.split("==", 1)[1] if "==" in package else None
        revision_matches = bool(
            not expected_revision
            or not catalog_git_revision
            or catalog_git_revision == expected_revision
        )
        package_version_matches = bool(
            not expected_package_version
            or not installed_revision
            or installed_revision == expected_package_version
        )
        if installed and (not revision_matches or not package_version_matches):
            compatible = False
            available = False
            state = "incompatible"
            runtime["detail"] = (
                f"installed version {installed_revision} does not match the catalog pin "
                f"{expected_revision or expected_package_version}"
            )
        return {
            "id": component["id"],
            "label": component["label"],
            "category": component["category"],
            "description": component.get("description"),
            "state": state,
            "installed": installed,
            "available": available,
            "configured": runtime.get("configured"),
            "compatible": compatible,
            "installable": bool(component.get("installable")),
            "experimental": bool(component.get("experimental")),
            "external_owner": component.get("external_owner"),
            "provides": component.get("provides") or {},
            "requires": component.get("requires") or [],
            "backend": component.get("backend"),
            "root": runtime.get("root"),
            "unit": runtime.get("unit"),
            "executable": runtime.get("executable"),
            "installed_version": installed_revision,
            "expected_revision": expected_revision,
            "revision_matches": revision_matches and package_version_matches,
            "detail": runtime.get("detail"),
            "checked_at": utc_now(),
        }

    def refresh(self) -> dict[str, Any]:
        rows: dict[str, dict[str, Any]] = {}
        components = list(self.document["components"])
        with ThreadPoolExecutor(
            max_workers=min(8, len(components)),
            thread_name_prefix="llm-component-probe",
        ) as executor:
            futures = {
                str(component["id"]): (component, executor.submit(self._probe_component, component))
                for component in components
            }
        for component_id, (component, future) in futures.items():
            try:
                rows[component_id] = future.result()
            except Exception as exc:
                rows[component_id] = {
                    "id": component["id"],
                    "label": component["label"],
                    "category": component["category"],
                    "description": component.get("description"),
                    "state": "broken",
                    "installed": False,
                    "available": False,
                    "configured": None,
                    "compatible": False,
                    "installable": bool(component.get("installable")),
                    "experimental": bool(component.get("experimental")),
                    "external_owner": component.get("external_owner"),
                    "provides": component.get("provides") or {},
                    "backend": component.get("backend"),
                    "detail": f"probe failed: {str(exc)[:500]}",
                    "checked_at": utc_now(),
                }
        with self._lock:
            self._cache = rows
            import time

            self._cache_monotonic = time.monotonic()
        return self.snapshot(start_refresh=False)

    def refresh_async(self) -> bool:
        with self._lock:
            if self._refresh_thread and self._refresh_thread.is_alive():
                return False
            self._refresh_thread = threading.Thread(
                target=self.refresh,
                daemon=True,
                name="llm-component-discovery",
            )
            self._refresh_thread.start()
            return True

    def wait_for_refresh(self, timeout: float = 30.0) -> dict[str, Any]:
        self.refresh_async()
        thread = self._refresh_thread
        if thread:
            thread.join(timeout=max(0.0, float(timeout)))
        return self.snapshot(start_refresh=False)

    def snapshot(self, *, start_refresh: bool = True) -> dict[str, Any]:
        import time

        with self._lock:
            rows = {key: dict(value) for key, value in self._cache.items()}
            age = time.monotonic() - self._cache_monotonic if self._cache_monotonic else None
            refreshing = bool(self._refresh_thread and self._refresh_thread.is_alive())
        stale = age is None or age >= self.cache_seconds
        if start_refresh and stale:
            self.refresh_async()
            refreshing = True
        if not rows:
            rows = {
                str(component["id"]): {
                    "id": component["id"],
                    "label": component["label"],
                    "category": component["category"],
                    "description": component.get("description"),
                    "state": "checking",
                    "installed": False,
                    "available": False,
                    "installable": bool(component.get("installable")),
                    "experimental": bool(component.get("experimental")),
                    "external_owner": component.get("external_owner"),
                    "provides": component.get("provides") or {},
                    "detail": "installation probe is running",
                }
                for component in self.document["components"]
            }
        available = {
            "backends": [],
            "companions": [],
            "tools": [],
        }
        for row in rows.values():
            if not row.get("available"):
                continue
            provides = row.get("provides") if isinstance(row.get("provides"), dict) else {}
            for key in available:
                available[key].extend(str(value) for value in provides.get(key, []))
        return {
            "schema_version": COMPONENT_SCHEMA_VERSION,
            "registry_path": str(self.path),
            "engines_root": str(self.engines_root),
            "refreshing": refreshing,
            "cache_age_seconds": round(age, 3) if age is not None else None,
            "components": rows,
            "available": {key: sorted(set(values)) for key, values in available.items()},
        }
