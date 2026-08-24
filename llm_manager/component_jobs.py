"""Durable, allowlisted component installation and model-download jobs."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from .component_registry import IMMUTABLE_GIT_REVISION_RE, ComponentRegistry
    from .runtime_store import SQLiteRuntimeStore
except ImportError:  # Support direct execution from the package directory.
    from component_registry import IMMUTABLE_GIT_REVISION_RE, ComponentRegistry
    from runtime_store import SQLiteRuntimeStore

TERMINAL_JOB_STATES = {"completed", "failed", "cancelled", "interrupted"}
ACTIVE_JOB_STATES = {"queued", "running", "cancelling"}
SAFE_REPO_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}/[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SAFE_LOCAL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SECRET_TEXT_RE = re.compile(r"(?:hf_[A-Za-z0-9]{12,}|sk-[A-Za-z0-9_-]{12,})")


class ManagedJobError(ValueError):
    pass


class JobCancelled(RuntimeError):
    pass


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _decode(value: str | None, fallback: Any) -> Any:
    try:
        return json.loads(value or "")
    except (TypeError, json.JSONDecodeError):
        return fallback


def _redact(value: str) -> str:
    result = SECRET_TEXT_RE.sub("[REDACTED]", str(value or ""))
    for key, secret in os.environ.items():
        if not secret or not any(marker in key.upper() for marker in ("TOKEN", "KEY", "SECRET", "PASSWORD")):
            continue
        if len(secret) >= 8:
            result = result.replace(secret, "[REDACTED]")
    return result


def _within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


class ComponentJobStore:
    def __init__(self, runtime_store: SQLiteRuntimeStore):
        self.runtime_store = runtime_store

    @staticmethod
    def _public(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "job_id": str(row["job_id"]),
            "job_kind": str(row["job_kind"]),
            "target_id": str(row["target_id"]),
            "status": str(row["status"]),
            "stage": str(row["stage"]),
            "progress": int(row["progress"]),
            "payload": _decode(row["payload_json"], {}),
            "result": _decode(row["result_json"], {}),
            "log_path": str(row["log_path"]),
            "cancel_requested": bool(row["cancel_requested"]),
            "error": _redact(str(row["error"] or "")) or None,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
        }

    def recover_interrupted(self) -> int:
        now = _utc_now()
        with self.runtime_store.connect() as connection, connection:
            cursor = connection.execute(
                "UPDATE component_jobs SET status='interrupted',stage='interrupted',pid=NULL,"
                "error=COALESCE(error,'API restarted before the job completed'),finished_at=?,updated_at=? "
                "WHERE status IN ('queued','running','cancelling')",
                (now, now),
            )
        return int(cursor.rowcount or 0)

    def active_for_target(self, job_kind: str, target_id: str) -> dict[str, Any] | None:
        with self.runtime_store.connect() as connection:
            row = connection.execute(
                "SELECT * FROM component_jobs WHERE job_kind=? AND target_id=? "
                "AND status IN ('queued','running','cancelling') ORDER BY created_at DESC LIMIT 1",
                (job_kind, target_id),
            ).fetchone()
        return self._public(row) if row else None

    def create(self, *, job_kind: str, target_id: str, payload: dict, log_path: Path) -> dict[str, Any]:
        job_id = uuid.uuid4().hex
        now = _utc_now()
        try:
            with self.runtime_store.connect() as connection, connection:
                connection.execute(
                    "INSERT INTO component_jobs(job_id,job_kind,target_id,status,stage,progress,payload_json,"
                    "result_json,log_path,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (job_id, job_kind, target_id, "queued", "queued", 0, _json(payload), "{}", str(log_path), now, now),
                )
        except sqlite3.IntegrityError as exc:
            raise ManagedJobError(f"an active {job_kind} job already exists for {target_id}") from exc
        return self.get(job_id)

    def get(self, job_id: str) -> dict[str, Any]:
        with self.runtime_store.connect() as connection:
            row = connection.execute("SELECT * FROM component_jobs WHERE job_id=?", (job_id,)).fetchone()
        if not row:
            raise KeyError(job_id)
        return self._public(row)

    def list(self, *, job_kind: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, min(500, int(limit)))
        with self.runtime_store.connect() as connection:
            if job_kind:
                rows = connection.execute(
                    "SELECT * FROM component_jobs WHERE job_kind=? ORDER BY created_at DESC LIMIT ?",
                    (job_kind, limit),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM component_jobs ORDER BY created_at DESC LIMIT ?", (limit,)
                ).fetchall()
        return [self._public(row) for row in rows]

    def update(self, job_id: str, **fields: Any) -> dict[str, Any]:
        allowed = {
            "status", "stage", "progress", "result_json", "pid", "cancel_requested",
            "error", "started_at", "finished_at",
        }
        values = {key: value for key, value in fields.items() if key in allowed}
        if "result_json" in values and not isinstance(values["result_json"], str):
            values["result_json"] = _json(values["result_json"])
        values["updated_at"] = _utc_now()
        assignments = ",".join(f"{key}=?" for key in values)
        with self.runtime_store.connect() as connection, connection:
            cursor = connection.execute(
                f"UPDATE component_jobs SET {assignments} WHERE job_id=?",  # columns are allowlisted above
                (*values.values(), job_id),
            )
            if cursor.rowcount != 1:
                raise KeyError(job_id)
        return self.get(job_id)


class ManagedJobRunner:
    """Runs only catalog installers and validated Hugging Face downloads."""

    def __init__(
        self,
        database_path: Path,
        registry: ComponentRegistry,
        *,
        models_dir: Path,
        logs_dir: Path,
    ):
        self.registry = registry
        self.engines_root = registry.engines_root.resolve()
        self.models_dir = Path(models_dir).expanduser().resolve()
        self.logs_dir = Path(logs_dir).expanduser().resolve() / "managed-jobs"
        self.store = ComponentJobStore(SQLiteRuntimeStore(Path(database_path)))
        self._processes: dict[str, subprocess.Popen] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._lock = threading.RLock()
        self.recovered_jobs = self.store.recover_interrupted()

    def _ensure_roots(self) -> None:
        for root in (self.engines_root, self.models_dir, self.logs_dir):
            root.mkdir(parents=True, exist_ok=True)
        try:
            self.logs_dir.chmod(0o700)
        except OSError:
            pass

    def list_jobs(self, *, job_kind: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        return self.store.list(job_kind=job_kind, limit=limit)

    def get_job(self, job_id: str, *, include_log: bool = False, log_lines: int = 200) -> dict[str, Any]:
        job = self.store.get(job_id)
        if include_log:
            path = Path(job["log_path"])
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
                job["log_tail"] = _redact("\n".join(lines[-max(1, min(1000, int(log_lines))):]))
            except OSError:
                job["log_tail"] = ""
        return job

    def _submit(self, *, job_kind: str, target_id: str, payload: dict, worker) -> dict[str, Any]:
        self._ensure_roots()
        with self._lock:
            active = self.store.active_for_target(job_kind, target_id)
            if active:
                raise ManagedJobError(f"an active {job_kind} job already exists for {target_id}")
            provisional = uuid.uuid4().hex
            log_path = self.logs_dir / f"{job_kind}-{target_id}-{provisional}.log"
            job = self.store.create(job_kind=job_kind, target_id=target_id, payload=payload, log_path=log_path)
            thread = threading.Thread(
                target=self._run_worker,
                args=(job["job_id"], worker),
                daemon=True,
                name=f"llm-{job_kind}-{target_id}"[:63],
            )
            self._threads[job["job_id"]] = thread
            thread.start()
        return self.store.get(job["job_id"])

    def install_component(self, component_id: str) -> dict[str, Any]:
        component = self.registry.component(component_id)
        if not component.get("installable"):
            raise ManagedJobError(f"component {component_id} is not installable by llm-manager")
        installer = component.get("installer") or {}
        stable = self.engines_root / str(installer.get("directory") or "")
        if stable.exists() or stable.is_symlink():
            raise ManagedJobError(
                f"{component_id} already has an install path; managed installers never overwrite existing software"
            )
        snapshot = self.registry.refresh()
        missing = [
            prerequisite
            for prerequisite in component.get("requires", [])
            if not snapshot.get("components", {}).get(prerequisite, {}).get("available")
        ]
        if missing:
            raise ManagedJobError(f"missing or incompatible prerequisites: {', '.join(missing)}")
        payload = {
            "component_id": component_id,
            "revision": installer.get("revision"),
            "package": installer.get("package"),
        }
        return self._submit(
            job_kind="component_install",
            target_id=component_id,
            payload=payload,
            worker=lambda job_id: self._install_component(job_id, component),
        )

    def download_model(
        self,
        *,
        repo_id: str,
        revision: str,
        local_name: str,
        include_patterns: list[str] | None = None,
    ) -> dict[str, Any]:
        if not SAFE_REPO_ID_RE.fullmatch(repo_id):
            raise ManagedJobError("repo_id must be an owner/model Hugging Face identifier")
        if not IMMUTABLE_GIT_REVISION_RE.fullmatch(str(revision or "")):
            raise ManagedJobError("revision must be a full 40-character immutable commit hash")
        if not SAFE_LOCAL_NAME_RE.fullmatch(local_name):
            raise ManagedJobError("local_name must be one safe directory segment")
        patterns = [str(value).strip() for value in (include_patterns or []) if str(value).strip()]
        if len(patterns) > 64:
            raise ManagedJobError("include_patterns is limited to 64 entries")
        for pattern in patterns:
            if "\x00" in pattern or "\n" in pattern or Path(pattern).is_absolute() or ".." in Path(pattern).parts:
                raise ManagedJobError(f"unsafe include pattern: {pattern!r}")
        destination = (self.models_dir / local_name).resolve()
        if not _within(destination, self.models_dir) or destination == self.models_dir:
            raise ManagedJobError("model destination escapes the configured models directory")
        if destination.exists() or destination.is_symlink():
            raise ManagedJobError("model destination already exists; downloads never overwrite models")
        payload = {
            "repo_id": repo_id,
            "revision": revision,
            "local_name": local_name,
            "include_patterns": patterns,
        }
        return self._submit(
            job_kind="model_download",
            target_id=local_name,
            payload=payload,
            worker=lambda job_id: self._download_model(job_id, payload),
        )

    def retry(self, job_id: str) -> dict[str, Any]:
        job = self.store.get(job_id)
        if job["status"] not in TERMINAL_JOB_STATES:
            raise ManagedJobError("only terminal jobs can be retried")
        if job["job_kind"] == "component_install":
            return self.install_component(job["target_id"])
        if job["job_kind"] == "model_download":
            return self.download_model(**job["payload"])
        raise ManagedJobError("unsupported job kind")

    def cancel(self, job_id: str) -> dict[str, Any]:
        job = self.store.get(job_id)
        if job["status"] in TERMINAL_JOB_STATES:
            return job
        self.store.update(job_id, status="cancelling", stage="cancelling", cancel_requested=1)
        with self._lock:
            process = self._processes.get(job_id)
        if process is not None and process.poll() is None:
            # Only signal the live Popen object owned by this API process. Persisted
            # PIDs are never signalled, so PID reuse cannot kill an unrelated process.
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
            threading.Thread(
                target=self._kill_after_grace,
                args=(job_id, process),
                daemon=True,
                name=f"llm-job-cancel-{job_id[:8]}",
            ).start()
        return self.store.get(job_id)

    def _kill_after_grace(self, job_id: str, process: subprocess.Popen) -> None:
        deadline = time.monotonic() + 10.0
        while process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.2)
        with self._lock:
            still_owned = self._processes.get(job_id) is process
        if still_owned and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

    def _cancelled(self, job_id: str) -> bool:
        try:
            return bool(self.store.get(job_id)["cancel_requested"])
        except KeyError:
            return True

    def _run_worker(self, job_id: str, worker) -> None:
        now = _utc_now()
        self.store.update(job_id, status="running", stage="preflight", progress=2, started_at=now)
        try:
            result = worker(job_id)
            if self._cancelled(job_id):
                raise JobCancelled("job cancelled")
            self.store.update(
                job_id,
                status="completed",
                stage="completed",
                progress=100,
                result_json=result or {},
                pid=None,
                finished_at=_utc_now(),
            )
        except JobCancelled as exc:
            self.store.update(
                job_id, status="cancelled", stage="cancelled", pid=None,
                error=str(exc), finished_at=_utc_now(),
            )
        except Exception as exc:
            self.store.update(
                job_id, status="failed", stage="failed", pid=None,
                error=_redact(str(exc))[:2000], finished_at=_utc_now(),
            )
        finally:
            with self._lock:
                self._processes.pop(job_id, None)
                self._threads.pop(job_id, None)

    def _log_path(self, job_id: str) -> Path:
        return Path(self.store.get(job_id)["log_path"])

    def _run(self, job_id: str, command: list[str], *, cwd: Path | None = None) -> None:
        if self._cancelled(job_id):
            raise JobCancelled("job cancelled")
        log_path = self._log_path(job_id)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as handle:
            try:
                log_path.chmod(0o600)
            except OSError:
                pass
            handle.write(f"[{_utc_now()}] running: {_redact(' '.join(command))}\n")
            handle.flush()
            process = subprocess.Popen(
                command,
                cwd=str(cwd) if cwd else None,
                stdout=handle,
                stderr=subprocess.STDOUT,
                text=True,
                start_new_session=True,
                env=dict(os.environ),
            )
            with self._lock:
                self._processes[job_id] = process
            self.store.update(job_id, pid=process.pid)
            returncode = process.wait()
            with self._lock:
                self._processes.pop(job_id, None)
            self.store.update(job_id, pid=None)
        if self._cancelled(job_id):
            raise JobCancelled("job cancelled")
        if returncode != 0:
            raise RuntimeError(f"command exited with status {returncode}; inspect the redacted job log")

    def _check_disk(self, root: Path, required_mib: int) -> None:
        root.mkdir(parents=True, exist_ok=True)
        free_mib = shutil.disk_usage(root).free // (1024 * 1024)
        if free_mib < required_mib:
            raise ManagedJobError(f"insufficient disk space: {free_mib} MiB free, {required_mib} MiB required")

    def _install_component(self, job_id: str, component: dict[str, Any]) -> dict[str, Any]:
        installer = component["installer"]
        required_mib = int(installer.get("disk_required_mib") or 1024)
        self._check_disk(self.engines_root, required_mib)
        staging_root = self.engines_root / ".llm-manager-staging" / job_id
        source = staging_root / "source"
        versions_root = self.engines_root / ".llm-manager-components"
        stable = self.engines_root / str(installer["directory"])
        if not _within(staging_root, self.engines_root) or not _within(stable, self.engines_root):
            raise ManagedJobError("component install path escapes the engines root")
        staging_root.mkdir(parents=True, exist_ok=False)
        try:
            kind = str(installer["kind"])
            revision = str(installer.get("revision") or "")
            if installer.get("repository"):
                self.store.update(job_id, stage="fetching", progress=10)
                self._run(job_id, ["git", "clone", "--filter=blob:none", "--no-checkout", str(installer["repository"]), str(source)])
                self._run(job_id, ["git", "-C", str(source), "fetch", "--depth=1", "origin", revision])
                self._run(job_id, ["git", "-C", str(source), "checkout", "--detach", "FETCH_HEAD"])
                actual = subprocess.run(
                    ["git", "-C", str(source), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
                ).stdout.strip()
                if actual != revision:
                    raise ManagedJobError(f"revision verification failed: expected {revision}, received {actual}")
            else:
                source.mkdir(parents=True)

            self.store.update(job_id, stage="installing", progress=45)
            if kind == "llamacpp":
                self._run(job_id, ["cmake", "-S", str(source), "-B", str(source / "build"), "-DGGML_CUDA=ON", "-DLLAMA_CURL=OFF"])
                self._run(job_id, ["cmake", "--build", str(source / "build"), "--config", "Release", "-j2"])
                if not (source / "build/bin/llama-server").is_file():
                    raise ManagedJobError("llama.cpp build completed without build/bin/llama-server")
            elif kind == "git-node":
                package_manager = str(installer.get("package_manager") or "npm")
                if package_manager == "pnpm":
                    self._run(job_id, ["corepack", "pnpm", "install", "--frozen-lockfile"], cwd=source)
                elif package_manager == "npm":
                    self._run(job_id, ["npm", "ci"], cwd=source)
                else:
                    raise ManagedJobError(f"unsupported package manager: {package_manager}")
                build_command = installer.get("build_command")
                if isinstance(build_command, list) and build_command:
                    command = [str(value) for value in build_command]
                    if command[0] == "pnpm":
                        command.insert(0, "corepack")
                    self._run(job_id, command, cwd=source)
            elif kind in {"git-python", "python-package"}:
                venv_root = source if kind == "python-package" else source / "venv"
                self._run(job_id, [sys.executable, "-m", "venv", str(venv_root)])
                python = str(venv_root / "bin/python")
                if kind == "python-package":
                    self._run(job_id, [python, "-m", "pip", "install", str(installer["package"])])
                elif installer.get("editable"):
                    self._run(job_id, [python, "-m", "pip", "install", "-e", "."], cwd=source)
                else:
                    requirements = source / str(installer.get("requirements") or "requirements.txt")
                    if not requirements.is_file():
                        raise ManagedJobError(f"pinned requirements file is missing: {requirements.relative_to(source)}")
                    self._run(job_id, [python, "-m", "pip", "install", "-r", str(requirements)], cwd=source)
            else:
                raise ManagedJobError(f"unsupported catalog installer kind: {kind}")

            if self._cancelled(job_id):
                raise JobCancelled("job cancelled")
            self.store.update(job_id, stage="promoting", progress=90)
            versions_root.mkdir(parents=True, exist_ok=True)
            identity = revision[:12] if revision else re.sub(r"[^A-Za-z0-9._-]", "-", str(installer.get("package") or job_id))
            version_target = versions_root / f"{component['id']}-{identity}"
            if stable.exists() or stable.is_symlink():
                raise ManagedJobError("the stable component path appeared during installation; refusing to overwrite it")
            reused_verified_version = version_target.is_dir() and not version_target.is_symlink()
            if reused_verified_version:
                # A prior attempt may have completed promotion of the immutable
                # version but failed before creating the stable link. That path is
                # safe to reuse; it was only created after install/smoke checks.
                shutil.rmtree(source, ignore_errors=True)
            elif version_target.exists() or version_target.is_symlink():
                raise ManagedJobError("the pinned component version path exists in an unsafe form")
            else:
                os.replace(source, version_target)
            temporary_link = self.engines_root / f".{stable.name}.{job_id}.tmp"
            temporary_link.symlink_to(version_target, target_is_directory=True)
            os.replace(temporary_link, stable)
            self.registry.refresh_async()
            return {
                "component_id": component["id"],
                "path": str(stable),
                "version_path": str(version_target),
                "reused_verified_version": reused_verified_version,
            }
        finally:
            shutil.rmtree(staging_root, ignore_errors=True)

    def _download_model(self, job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        self._check_disk(self.models_dir, 2048)
        staging_root = self.models_dir / ".llm-manager-staging" / job_id
        destination = self.models_dir / str(payload["local_name"])
        if not _within(staging_root, self.models_dir) or not _within(destination, self.models_dir):
            raise ManagedJobError("model path escapes the models root")
        staging_root.mkdir(parents=True, exist_ok=False)
        try:
            self.store.update(job_id, stage="downloading", progress=10)
            downloader_state = self.registry.refresh()["components"]["huggingface-cli"]
            if not downloader_state.get("available"):
                raise ManagedJobError("Hugging Face downloader is unavailable; install that component first")
            downloader = downloader_state.get("executable")
            downloader_name = Path(str(downloader or "")).name
            patterns = [str(value) for value in payload.get("include_patterns", [])]
            if downloader_name in {"hf", "huggingface-cli"}:
                command = [
                    str(downloader), "download", str(payload["repo_id"]),
                    "--revision", str(payload["revision"]), "--local-dir", str(staging_root),
                ]
                for pattern in patterns:
                    command.extend(["--include", pattern])
            else:
                command = [
                    str(downloader or sys.executable),
                    "-c",
                    "from huggingface_hub import snapshot_download;import sys;"
                    "snapshot_download(repo_id=sys.argv[1],revision=sys.argv[2],local_dir=sys.argv[3],"
                    "allow_patterns=(sys.argv[4:] or None))",
                    str(payload["repo_id"]),
                    str(payload["revision"]),
                    str(staging_root),
                    *patterns,
                ]
            self._run(job_id, command)
            self.store.update(job_id, stage="validating", progress=85)
            if not any(path.is_file() for path in staging_root.rglob("*") if ".cache" not in path.parts):
                raise ManagedJobError("download produced no model files")
            for path in staging_root.rglob("*"):
                if path.is_symlink() and not _within(path, staging_root):
                    raise ManagedJobError(f"download contains a symlink outside its model folder: {path.name}")
            if destination.exists() or destination.is_symlink():
                raise ManagedJobError("model destination appeared during download; refusing to overwrite it")
            self.store.update(job_id, stage="promoting", progress=95)
            os.replace(staging_root, destination)
            return {
                "repo_id": payload["repo_id"],
                "revision": payload["revision"],
                "model_directory": str(destination),
            }
        finally:
            if staging_root.exists():
                shutil.rmtree(staging_root, ignore_errors=True)
