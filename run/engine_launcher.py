#!/usr/bin/env python3
"""
engine_launcher.py - Compatibility wrapper for existing systemd units.

Backend-specific launchers live under run/launch_*.py. This file remains the
stable systemd entrypoint and dispatches through the authoritative runtime
registry and persisted per-slot backend selection.
"""

import argparse
import json
import os
import pathlib
import re
import socket
import subprocess
import sys
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parent.parent
RUNTIME_HOME = pathlib.Path(os.getenv("LLM_MANAGER_HOME", str(ROOT)))
STATE_DIR = pathlib.Path(os.getenv("LLM_MANAGER_STATE_DIR", str(RUNTIME_HOME / "run" / "state")))
SLOT_BACKENDS_PATH = STATE_DIR / "slot_backends.json"
SLOT_RUNTIME_SETTINGS_PATH = STATE_DIR / "slot_runtime_settings.json"
SLOT_GPU_ASSIGNMENTS_PATH = STATE_DIR / "slot_gpu_assignments.json"
MODELS_DIR = os.getenv(
    "SERVER_MODELS_DIR",
    os.getenv("MODELS_DIR", "/srv/2bananas/engines/models"),
)
SUPPORTED_BACKENDS = {"tgw", "vllm", "tabbyapi", "llamacpp"}
SLOT_MODES = ("chat", "intent", "small", "embed")
DEFAULT_SLOT_BACKENDS = {"chat": "tgw", "intent": "tgw", "small": "tgw", "embed": "vllm"}
PORT_TO_MODE = {"8500": "chat", "8501": "intent", "8502": "small", "8503": "embed"}
DEFAULT_VLLM_PYTHON_CANDIDATES = (
    "/srv/2bananas/engines/vllm-env/bin/python3",
    "/srv/2bananas/engines/vllm-env/bin/python",
    "/srv/2bananas/engines/llm-env/bin/python3",
    "/srv/2bananas/engines/llm-env/bin/python",
)
MODEL_TO_MODE = {
    "chat_active_model": "chat",
    "intent_active_model": "intent",
    "small_active_model": "small",
    "embed_active_model": "embed",
}
EX_TEMPFAIL = 75
EX_CONFIG = 78
MIN_RUNTIME_CONTEXT = 512
MAX_RUNTIME_CONTEXT = 2_097_152
ALLOWED_LLAMA_CPP_PARALLEL = {1, 2, 4, 8}

sys.path.insert(0, str(ROOT))
try:
    from llm_manager.backend_registry import (
        SUPPORTED_BACKENDS,
        backend_supports_kind,
        backend_supports_task,
        probe_backend,
        resolve_vllm_python,
    )
    from llm_manager.model_inspector import detect_kind as _detect_kind
    from llm_manager.runtime_env import read_runtime_env as _read_runtime_env
except Exception:
    backend_supports_kind = None
    backend_supports_task = None
    probe_backend = None
    resolve_vllm_python = None
    _detect_kind = None
    _read_runtime_env = None


class EnginePreflightError(RuntimeError):
    def __init__(
        self,
        failure_type: str,
        detail: str,
        *,
        exit_code: int = EX_CONFIG,
        retryable: bool = False,
    ):
        super().__init__(detail)
        self.failure_type = str(failure_type)
        self.detail = str(detail)
        self.exit_code = int(exit_code)
        self.retryable = bool(retryable)


def _runtime_env() -> dict[str, str]:
    if _read_runtime_env is None:
        return dict(os.environ)
    secrets_dir = pathlib.Path(os.getenv("LLM_MANAGER_SECRETS_DIR", str(RUNTIME_HOME / "secrets")))
    project_env_path = secrets_dir / ".env"
    global_env_path = pathlib.Path(
        os.getenv("LLM_MANAGER_GLOBAL_ENV_PATH", "/srv/2bananas/secrets/global.env")
    )
    return _read_runtime_env(
        project_env_path=project_env_path,
        global_env_path=global_env_path,
    )


def _read_slot_backends() -> dict[str, str]:
    data = dict(DEFAULT_SLOT_BACKENDS)
    if not SLOT_BACKENDS_PATH.exists():
        return data
    try:
        raw = json.loads(SLOT_BACKENDS_PATH.read_text())
    except Exception:
        return data
    if not isinstance(raw, dict):
        return data
    for mode in SLOT_MODES:
        backend = str(raw.get(mode, "") or "").strip().lower()
        if backend in SUPPORTED_BACKENDS:
            data[mode] = backend
    return data


def _read_state_object(path: pathlib.Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return raw if isinstance(raw, dict) else {}


def _runtime_settings_for_mode(mode: str) -> dict:
    """Read only validated launcher settings from the persisted slot state."""
    mode_key = _normalize_mode(mode)
    slots = _read_state_object(SLOT_RUNTIME_SETTINGS_PATH).get("slots", {})
    raw = slots.get(mode_key, {}) if isinstance(slots, dict) else {}
    if not isinstance(raw, dict):
        return {}
    settings: dict[str, int | str] = {}
    try:
        max_seq_len = int(raw.get("max_seq_len"))
    except (TypeError, ValueError):
        max_seq_len = 0
    if MIN_RUNTIME_CONTEXT <= max_seq_len <= MAX_RUNTIME_CONTEXT:
        settings["max_seq_len"] = max_seq_len
    try:
        parallel = int(raw.get("llama_cpp_parallel"))
    except (TypeError, ValueError):
        parallel = 0
    if parallel in ALLOWED_LLAMA_CPP_PARALLEL:
        settings["llama_cpp_parallel"] = parallel
    fit = str(raw.get("llama_cpp_fit") or "").strip().lower()
    if fit in {"on", "off"}:
        settings["llama_cpp_fit"] = fit
    return settings


def _normalize_mode(mode: str | None) -> str:
    text = str(mode or "").strip().lower()
    if text == "util":
        return "small"
    return text if text in SLOT_MODES else "chat"


def _mode_for_launch(api_port: str, model: str) -> str:
    from_port = PORT_TO_MODE.get(str(api_port).strip())
    if from_port:
        return from_port

    model_text = str(model or "").strip()
    from_model = MODEL_TO_MODE.get(model_text)
    if from_model:
        return from_model
    if ":" in model_text:
        left = model_text.split(":", 1)[0].strip().lower()
        if left in {*SLOT_MODES, "util"}:
            return _normalize_mode(left)
    return "chat"


def _backend_for_mode(mode: str, env: dict[str, str] | None = None) -> str:
    mode_key = _normalize_mode(mode)
    env_key = f"LLM_{mode_key.upper()}_BACKEND"
    source = env if isinstance(env, dict) else os.environ
    env_backend = str(source.get(env_key, "") or "").strip().lower()
    if env_backend in SUPPORTED_BACKENDS:
        return env_backend
    backends = _read_slot_backends()
    backend = str(backends.get(mode_key, DEFAULT_SLOT_BACKENDS[mode_key]) or "tgw").strip().lower()
    return backend if backend in SUPPORTED_BACKENDS else "tgw"


def _gpu_for_mode(mode: str) -> int | None:
    """Return the explicitly persisted physical GPU for a managed UI slot."""
    mode_key = _normalize_mode(mode)
    slots = _read_state_object(SLOT_GPU_ASSIGNMENTS_PATH).get("slots", {})
    if not isinstance(slots, dict):
        return None
    try:
        device = int(str(slots.get(mode_key)).strip())
    except (TypeError, ValueError):
        return None
    return device if 0 <= device <= 255 else None


def _launcher_path_for_backend(backend: str) -> pathlib.Path:
    run_dir = pathlib.Path(__file__).resolve().parent
    name = {
        "tgw": "launch_tgw.py",
        "vllm": "launch_vllm.py",
        "tabbyapi": "launch_tabbyapi.py",
        "llamacpp": "launch_llamacpp.py",
    }.get(backend, "launch_tgw.py")
    path = run_dir / name
    if not path.exists() and backend != "tgw":
        return run_dir / "launch_tgw.py"
    return path


def _resolve_model_path(model: str) -> pathlib.Path:
    model_text = str(model or "").strip()
    model_path = pathlib.Path(model_text)
    if not model_path.is_absolute():
        model_path = pathlib.Path(MODELS_DIR) / model_text
    models_root = pathlib.Path(MODELS_DIR).resolve()
    resolved = model_path.resolve()
    if resolved != models_root and not resolved.is_relative_to(models_root):
        raise EnginePreflightError("configuration_error", "model path escapes the managed model root")
    if not resolved.exists() or not resolved.is_dir():
        raise EnginePreflightError("missing_model", f"model alias or directory is missing: {model_text}")
    return resolved


def _model_kind_for_launch(model: str) -> str:
    model_path = _resolve_model_path(model)
    if _detect_kind is None:
        return "unknown"
    try:
        return str(_detect_kind(model_path) or "unknown").strip().lower() or "unknown"
    except Exception:
        return "unknown"


def _backend_supports_kind(backend: str, kind: str) -> bool:
    if backend_supports_kind is not None:
        return bool(backend_supports_kind(backend, kind))
    backend_key = str(backend or "").strip().lower()
    model_kind = str(kind or "unknown").strip().lower()
    if backend_key == "tgw":
        return model_kind in {"exl3", "gguf", "transformers"}
    if backend_key == "tabbyapi":
        return model_kind in {"exl2", "exl3"}
    if backend_key == "vllm":
        return model_kind in {"transformers", "awq", "gptq", "lora"}
    if backend_key == "llamacpp":
        return model_kind == "gguf"
    return False


def _vllm_available(env: dict[str, str] | None = None) -> bool:
    source = env if isinstance(env, dict) else dict(os.environ)
    if resolve_vllm_python is not None:
        candidate, _ = resolve_vllm_python(source, probe=True)
        if candidate:
            os.environ["VLLM_PYTHON_BIN"] = candidate
            return True
        return False
    configured = str(source.get("VLLM_PYTHON_BIN", "") or "").strip()
    candidates: list[str] = []
    if configured:
        candidates.append(configured)
    candidates.extend(DEFAULT_VLLM_PYTHON_CANDIDATES)

    seen: set[str] = set()
    for candidate in candidates:
        if not candidate:
            continue
        path = pathlib.Path(candidate)
        candidate_path = str(path)
        if candidate_path in seen:
            continue
        seen.add(candidate_path)
        if not path.exists() or not os.access(candidate_path, os.X_OK):
            continue
        try:
            probe = subprocess.run(
                [candidate_path, "-c", "import vllm"],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
        except Exception:
            continue
        if probe.returncode == 0:
            os.environ["VLLM_PYTHON_BIN"] = candidate_path
            return True

    return False


def _backend_supports_mode(backend: str, mode: str) -> bool:
    required_task = "embeddings" if mode == "embed" else "chat"
    if backend_supports_task is not None:
        return bool(backend_supports_task(backend, required_task))
    if mode == "embed":
        return backend == "vllm"
    return backend in SUPPORTED_BACKENDS


def _port_available(host: str, port: int) -> bool:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    address = (host, port, 0, 0) if family == socket.AF_INET6 else (host, port)
    try:
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(address)
    except OSError:
        return False
    return True


def preflight_launch(
    *,
    api_port: str,
    model: str,
    max_seq_len: str,
    listen_host: str,
    env: dict[str, str] | None = None,
    check_port: bool = True,
) -> dict:
    runtime_env = dict(env) if isinstance(env, dict) else _runtime_env()
    mode = _mode_for_launch(api_port, model)
    backend = _backend_for_mode(mode, runtime_env)

    try:
        port = int(str(api_port).strip())
    except ValueError as exc:
        raise EnginePreflightError("configuration_error", "API port must be an integer") from exc
    if not 1 <= port <= 65535:
        raise EnginePreflightError("configuration_error", "API port must be between 1 and 65535")
    try:
        sequence_length = int(str(max_seq_len).strip())
    except ValueError as exc:
        raise EnginePreflightError("configuration_error", "maximum sequence length must be an integer") from exc
    if sequence_length <= 0:
        raise EnginePreflightError("configuration_error", "maximum sequence length must be greater than zero")

    model_path = _resolve_model_path(model)
    model_kind = _model_kind_for_launch(model)
    if not _backend_supports_mode(backend, mode):
        raise EnginePreflightError(
            "configuration_error",
            f"backend={backend} does not provide the required {mode} task",
        )
    if not _backend_supports_kind(backend, model_kind):
        raise EnginePreflightError(
            "configuration_error",
            f"backend={backend} is incompatible with model_kind={model_kind}",
        )

    if backend == "vllm" and not _vllm_available(runtime_env):
        raise EnginePreflightError("missing_backend", "configured vllm runtime is unavailable")
    if backend != "vllm" and probe_backend is not None:
        runtime = probe_backend(backend, env=runtime_env)
        if not bool(runtime.get("available", False)):
            raise EnginePreflightError(
                "missing_backend",
                f"configured {backend} runtime is unavailable: {runtime.get('detail') or 'probe failed'}",
            )

    launcher = _launcher_path_for_backend(backend)
    if not launcher.is_file():
        raise EnginePreflightError("missing_backend", f"launcher for backend={backend} is missing")
    if check_port and not _port_available(str(listen_host), port):
        raise EnginePreflightError(
            "port_collision",
            f"listen address {listen_host}:{port} is already occupied",
            exit_code=EX_TEMPFAIL,
            retryable=True,
        )

    return {
        "mode": mode,
        "backend": backend,
        "model_alias": str(model),
        "model_path": model_path,
        "model_kind": model_kind,
        "launcher": launcher,
        "api_port": port,
        "max_seq_len": sequence_length,
        "listen_host": str(listen_host),
        "runtime_env": runtime_env,
    }


def _incident_key(mode: str, failure_type: str, backend: str, model_alias: str) -> str:
    return ":".join((
        "engine_preflight",
        str(mode or "unknown"),
        str(failure_type or "unknown"),
        str(backend or "unknown"),
        pathlib.Path(str(model_alias or "unknown")).name,
    ))


def _redact_detail(detail: str) -> str:
    text = str(detail or "")
    patterns = (
        r"(?i)\b(?:sk|hf)_[A-Za-z0-9_-]{8,}\b",
        r"(?i)\bsk-[A-Za-z0-9_-]{8,}\b",
        r"(?i)\b(?:api[_-]?key|token|secret|password)\s*[=:]\s*\S+",
    )
    for pattern in patterns:
        text = re.sub(pattern, "[REDACTED]", text)
    return text[:500]


def _emit_event(
    event: str,
    *,
    level: str,
    message: str,
    mode: str,
    **fields,
) -> None:
    payload = {
        "schema_version": 1,
        "ts": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "level": level,
        "project_id": "llm-manager",
        "service_id": f"llm-{mode}",
        "component": "engine_launcher",
        "environment": os.getenv("APP_ENV", "production"),
        "event": event,
        "msg": message[:1024],
        **fields,
    }
    if level in {"error", "critical"}:
        payload.setdefault("error_code", "engine_preflight_failed")
        payload.setdefault("handled", True)
    print(
        json.dumps(payload, sort_keys=True, separators=(",", ":")),
        file=sys.stderr if level in {"error", "critical"} else sys.stdout,
        flush=True,
    )


def _emit_preflight_failure(exc: EnginePreflightError, *, mode: str, backend: str, model_alias: str) -> None:
    _emit_event(
        "engine_preflight_failed",
        level="error",
        message="Engine preflight failed",
        mode=mode,
        failure_type=exc.failure_type,
        retryable=exc.retryable,
        exit_code=exc.exit_code,
        lane=mode,
        backend=backend,
        model_alias=pathlib.Path(str(model_alias or "")).name,
        incident_key=_incident_key(mode, exc.failure_type, backend, model_alias),
        detail=_redact_detail(exc.detail),
    )


def main():
    parser = argparse.ArgumentParser(description="Dispatch a managed model slot to its selected inference backend")
    parser.add_argument("--api-port", required=True, help="API listen port")
    parser.add_argument("--model", required=True, help="Model directory name (or symlink)")
    parser.add_argument("--max-seq-len", required=True, help="Max sequence length")
    parser.add_argument("--listen-host", default="127.0.0.1", help="Listen host")
    parser.add_argument("--webui", action="store_true", help="Enable TGW WebUI for this launch")
    parser.add_argument("--preflight-only", action="store_true", help="Validate configuration and exit without launching")
    parser.add_argument("--skip-port-check", action="store_true", help="Do not validate listen-port availability")
    args = parser.parse_args()

    mode = _mode_for_launch(args.api_port, args.model)
    runtime_env = _runtime_env()
    runtime_settings = _runtime_settings_for_mode(mode)
    effective_max_seq_len = str(runtime_settings.get("max_seq_len", args.max_seq_len))
    backend = _backend_for_mode(mode, runtime_env)
    try:
        plan = preflight_launch(
            api_port=args.api_port,
            model=args.model,
            max_seq_len=effective_max_seq_len,
            listen_host=args.listen_host,
            env=runtime_env,
            check_port=not args.skip_port_check,
        )
    except EnginePreflightError as exc:
        _emit_preflight_failure(exc, mode=mode, backend=backend, model_alias=args.model)
        return exc.exit_code

    model_kind = str(plan["model_kind"])
    launcher = pathlib.Path(plan["launcher"])
    runtime_env = dict(plan["runtime_env"])
    if args.preflight_only:
        _emit_event(
            "engine.preflight_succeeded",
            level="info",
            message="Engine preflight succeeded",
            mode=mode,
            lane=mode,
            backend=backend,
            model_alias=pathlib.Path(args.model).name,
            model_kind=model_kind,
            port_checked=not args.skip_port_check,
        )
        return 0

    cmd = [
        sys.executable,
        str(launcher),
        "--api-port",
        args.api_port,
        "--model", args.model,
        "--max-seq-len",
        effective_max_seq_len,
        "--listen-host",
        args.listen_host,
    ]

    if backend == "tgw":
        if args.webui:
            cmd.append("--webui")
        else:
            cmd.append("--no-webui")
    else:
        slot_prefix = f"LLM_{mode.upper()}_"
        runtime_gpu = str(runtime_env.get("LLM_RUNTIME_CUDA_VISIBLE_DEVICES") or "").strip()
        persisted_gpu = _gpu_for_mode(mode)
        cuda_visible_devices = (
            runtime_gpu
            or (str(persisted_gpu) if persisted_gpu is not None else "")
            or str(
                runtime_env.get(
                    f"{slot_prefix}CUDA_VISIBLE_DEVICES",
                    runtime_env.get("CUDA_VISIBLE_DEVICES", ""),
                )
                or ""
            ).strip()
        )
        if cuda_visible_devices:
            cmd += ["--cuda-visible-devices", cuda_visible_devices]
        if backend == "vllm" and mode == "embed":
            cmd += ["--task", "embed"]
        if backend == "vllm":
            gpu_memory = str(
                runtime_env.get(
                    f"{slot_prefix}VLLM_GPU_MEMORY_UTILIZATION",
                    runtime_env.get("VLLM_GPU_MEMORY_UTILIZATION", "0.9"),
                )
            ).strip()
            tensor_parallel = str(
                runtime_env.get(
                    f"{slot_prefix}VLLM_TENSOR_PARALLEL_SIZE",
                    runtime_env.get("VLLM_TENSOR_PARALLEL_SIZE", "1"),
                )
            ).strip()
            cmd += ["--gpu-memory-utilization", gpu_memory, "--tensor-parallel-size", tensor_parallel]
        if backend == "llamacpp":
            parallel = str(
                runtime_settings.get(
                    "llama_cpp_parallel",
                    runtime_env.get(
                        f"{slot_prefix}LLAMA_CPP_PARALLEL",
                        runtime_env.get("LLAMA_CPP_PARALLEL", "1"),
                    ),
                )
            )
            fit = str(
                runtime_settings.get(
                    "llama_cpp_fit",
                    runtime_env.get(
                        f"{slot_prefix}LLAMA_CPP_FIT",
                        runtime_env.get("LLAMA_CPP_FIT", "off"),
                    ),
                )
            )
            cmd += [
                "--n-gpu-layers",
                str(
                    runtime_env.get(
                        f"{slot_prefix}LLAMA_CPP_N_GPU_LAYERS",
                        runtime_env.get("LLAMA_CPP_N_GPU_LAYERS", "-1"),
                    )
                ),
                "--parallel",
                parallel,
                "--fit",
                fit,
            ]
            tensor_split = str(
                runtime_env.get(
                    f"{slot_prefix}LLAMA_CPP_TENSOR_SPLIT",
                    runtime_env.get("LLAMA_CPP_TENSOR_SPLIT", ""),
                )
            ).strip()
            if tensor_split:
                cmd += ["--tensor-split", tensor_split]

    _emit_event(
        "component.started",
        level="info",
        message="LLM engine launcher started",
        mode=mode,
        backend=backend,
        model_kind=model_kind,
        launcher=launcher.name,
        model_alias=pathlib.Path(args.model).name,
        listen_port=int(args.api_port),
        effective_log_level=os.getenv("LOG_LEVEL", "INFO").lower(),
        log_format="json",
    )
    os.execv(sys.executable, cmd)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
