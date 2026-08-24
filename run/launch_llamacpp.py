#!/usr/bin/env python3
"""Launch a managed llama.cpp OpenAI-compatible server for one GGUF model."""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from llm_manager.backend_registry import resolve_llamacpp_server
from llm_manager.model_inspector import detect_kind

MODELS_DIR = os.getenv("SERVER_MODELS_DIR", os.getenv("MODELS_DIR", "/srv/2bananas/engines/models"))


def _select_gguf(model_path: pathlib.Path, configured_name: str | None = None) -> pathlib.Path:
    if configured_name:
        candidate = (model_path / configured_name).resolve()
        if candidate.parent != model_path.resolve() or not candidate.is_file() or candidate.suffix.lower() != ".gguf":
            raise SystemExit(f"[launch-llamacpp] configured GGUF is invalid: {configured_name}")
        return candidate
    candidates = sorted(path for path in model_path.iterdir() if path.is_file() and path.suffix.lower() == ".gguf")
    if len(candidates) != 1:
        raise SystemExit(
            f"[launch-llamacpp] expected exactly one top-level GGUF in {model_path}, found {len(candidates)}; "
            "set LLAMA_CPP_MODEL_FILENAME to disambiguate"
        )
    return candidates[0]


def _normalize_fit(value: str | None) -> str:
    mode = str(value or "off").strip().lower()
    if mode not in {"on", "off"}:
        raise SystemExit(f"[launch-llamacpp] --fit must be on or off, got: {value}")
    return mode


def _model_override_kv(model_path: pathlib.Path) -> list[str]:
    config_path = model_path / "llm-manager.json"
    if not config_path.is_file():
        return []
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise SystemExit(f"[launch-llamacpp] invalid {config_path.name}: {exc}") from exc
    section = raw.get("llamacpp", {}) if isinstance(raw, dict) else {}
    values = section.get("override_kv", []) if isinstance(section, dict) else []
    if not isinstance(values, list):
        raise SystemExit(f"[launch-llamacpp] {config_path.name} llamacpp.override_kv must be a list")
    overrides: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if not text or "\n" in text or "\r" in text or "\x00" in text:
            raise SystemExit(f"[launch-llamacpp] {config_path.name} contains an invalid override_kv entry")
        overrides.append(text)
    if len(overrides) > 16:
        raise SystemExit(f"[launch-llamacpp] {config_path.name} contains too many override_kv entries")
    return overrides


def _model_speculation_args(model_path: pathlib.Path) -> list[str]:
    config_path = model_path / "llm-manager.json"
    if not config_path.is_file():
        return []
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise SystemExit(f"[launch-llamacpp] invalid {config_path.name}: {exc}") from exc
    section = raw.get("llamacpp", {}) if isinstance(raw, dict) else {}
    if not isinstance(section, dict) or "spec_type" not in section:
        return []
    spec_type = str(section.get("spec_type") or "").strip()
    if spec_type not in {"none", "draft-mtp"}:
        raise SystemExit(
            f"[launch-llamacpp] {config_path.name} llamacpp.spec_type must be none or draft-mtp"
        )
    args = ["--spec-type", spec_type]
    if spec_type == "draft-mtp":
        try:
            draft_max = int(section.get("spec_draft_n_max", 1))
        except (TypeError, ValueError) as exc:
            raise SystemExit(
                f"[launch-llamacpp] {config_path.name} llamacpp.spec_draft_n_max must be an integer"
            ) from exc
        if not 1 <= draft_max <= 8:
            raise SystemExit(
                f"[launch-llamacpp] {config_path.name} llamacpp.spec_draft_n_max must be between 1 and 8"
            )
        args += ["--spec-draft-n-max", str(draft_max)]
    return args


def _model_runtime_args(model_path: pathlib.Path) -> list[str]:
    config_path = model_path / "llm-manager.json"
    if not config_path.is_file():
        return []
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise SystemExit(f"[launch-llamacpp] invalid {config_path.name}: {exc}") from exc
    section = raw.get("llamacpp", {}) if isinstance(raw, dict) else {}
    if not isinstance(section, dict):
        return []
    args: list[str] = []
    for key, enabled_arg, disabled_arg in (
        ("warmup", "--warmup", "--no-warmup"),
        ("kv_offload", "--kv-offload", "--no-kv-offload"),
    ):
        if key not in section:
            continue
        enabled = section[key]
        if not isinstance(enabled, bool):
            raise SystemExit(f"[launch-llamacpp] {config_path.name} llamacpp.{key} must be a boolean")
        args.append(enabled_arg if enabled else disabled_arg)
    return args


def main() -> None:
    parser = argparse.ArgumentParser(description="Launch llama.cpp server")
    parser.add_argument("--api-port", required=True, type=int)
    parser.add_argument("--model", required=True, help="Managed model directory name or absolute path")
    parser.add_argument("--max-seq-len", default="8192")
    parser.add_argument("--listen-host", default="127.0.0.1")
    parser.add_argument("--model-dir", default=MODELS_DIR)
    parser.add_argument("--cuda-visible-devices", default=None)
    parser.add_argument("--n-gpu-layers", default=os.getenv("LLAMA_CPP_N_GPU_LAYERS", "-1"))
    parser.add_argument("--parallel", default=os.getenv("LLAMA_CPP_PARALLEL", "1"))
    parser.add_argument("--tensor-split", default=os.getenv("LLAMA_CPP_TENSOR_SPLIT", ""))
    parser.add_argument(
        "--fit",
        default=os.getenv("LLAMA_CPP_FIT", "off"),
        help="llama.cpp automatic device-memory fitting (on|off); disabled because llm-manager supplies explicit limits",
    )
    args = parser.parse_args()
    fit = _normalize_fit(args.fit)

    models_root = pathlib.Path(args.model_dir).resolve()
    requested = pathlib.Path(args.model)
    model_path = (requested if requested.is_absolute() else models_root / requested).resolve()
    if model_path != models_root and not model_path.is_relative_to(models_root):
        raise SystemExit(f"[launch-llamacpp] model path escapes managed root: {model_path}")
    if not model_path.is_dir():
        raise SystemExit(f"[launch-llamacpp] model directory not found: {model_path}")
    if detect_kind(model_path) != "gguf":
        raise SystemExit(f"[launch-llamacpp] unsupported model kind for {model_path.name}")

    gguf = _select_gguf(model_path, os.getenv("LLAMA_CPP_MODEL_FILENAME"))
    override_kv = _model_override_kv(model_path)
    speculation_args = _model_speculation_args(model_path)
    runtime_args = _model_runtime_args(model_path)
    binary = resolve_llamacpp_server(dict(os.environ))
    if not binary:
        raise SystemExit("[launch-llamacpp] llama-server binary not found")
    if args.cuda_visible_devices is not None:
        os.environ["CUDA_VISIBLE_DEVICES"] = str(args.cuda_visible_devices)

    cmd = [
        binary,
        "--host", args.listen_host,
        "--port", str(args.api_port),
        "--model", str(gguf),
        "--alias", model_path.name,
        "--ctx-size", str(args.max_seq_len),
        "--n-gpu-layers", str(args.n_gpu_layers),
        "--parallel", str(args.parallel),
        "--fit", fit,
        "--jinja",
    ]
    if str(args.tensor_split).strip():
        cmd += ["--tensor-split", str(args.tensor_split).strip()]
    if override_kv:
        cmd += ["--override-kv", ",".join(override_kv)]
    cmd += speculation_args
    cmd += runtime_args

    print(
        f"[launch-llamacpp] model={model_path.name} gguf={gguf.name} port={args.api_port} "
        f"gpu_layers={args.n_gpu_layers} parallel={args.parallel} fit={fit} overrides={len(override_kv)} "
        f"spec_type={(speculation_args[1] if speculation_args else 'none')} "
        f"runtime_args={','.join(runtime_args) or 'default'}",
        flush=True,
    )
    os.execv(binary, cmd)


if __name__ == "__main__":
    main()
