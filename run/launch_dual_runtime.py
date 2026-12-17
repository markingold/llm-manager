#!/usr/bin/env python3
"""Launch an explicitly configured two-GPU LLM runtime."""

from __future__ import annotations

import os
import pathlib
import sys


def required(name: str) -> str:
    value = str(os.getenv(name) or "").strip()
    if not value:
        print(f"[launch-dual-runtime] {name} is required", file=sys.stderr)
        raise SystemExit(78)
    return value


def main() -> None:
    project_root = pathlib.Path(__file__).resolve().parent.parent
    backend = str(os.getenv("LLM_DUAL_BACKEND") or "llamacpp").strip().lower()
    model = required("LLM_DUAL_MODEL")
    port = str(os.getenv("LLM_DUAL_PORT") or "8520").strip()
    context = str(os.getenv("LLM_DUAL_MAX_SEQ_LEN") or "32768").strip()
    cuda_devices = str(os.getenv("LLM_DUAL_CUDA_VISIBLE_DEVICES") or "0,1").strip()
    visible = [value.strip() for value in cuda_devices.split(",") if value.strip()]
    if len(visible) != 2 or len(set(visible)) != 2:
        print("[launch-dual-runtime] physical device mapping must contain exactly two unique GPUs", file=sys.stderr)
        raise SystemExit(78)

    if backend == "llamacpp":
        script = project_root / "run" / "launch_llamacpp.py"
        args = [
            sys.executable,
            str(script),
            "--api-port",
            port,
            "--model",
            model,
            "--max-seq-len",
            context,
            "--cuda-visible-devices",
            cuda_devices,
            "--n-gpu-layers",
            str(os.getenv("LLM_DUAL_LLAMA_CPP_N_GPU_LAYERS") or "-1"),
            "--parallel",
            str(os.getenv("LLM_DUAL_LLAMA_CPP_PARALLEL") or "1"),
            "--tensor-split",
            str(os.getenv("LLM_DUAL_LLAMA_CPP_TENSOR_SPLIT") or "1,1"),
            "--fit",
            "off",
        ]
    elif backend == "vllm":
        script = project_root / "run" / "launch_vllm.py"
        args = [
            sys.executable,
            str(script),
            "--api-port",
            port,
            "--model",
            model,
            "--max-seq-len",
            context,
            "--cuda-visible-devices",
            cuda_devices,
            "--tensor-parallel-size",
            "2",
            "--gpu-memory-utilization",
            str(os.getenv("LLM_DUAL_VLLM_GPU_MEMORY_UTILIZATION") or "0.90"),
            "--task",
            "generate",
        ]
    else:
        print("[launch-dual-runtime] LLM_DUAL_BACKEND must be llamacpp or vllm", file=sys.stderr)
        raise SystemExit(78)
    os.execv(sys.executable, args)


if __name__ == "__main__":
    main()
