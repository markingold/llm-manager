#!/usr/bin/env python3
"""Fail fast unless the CUDA device exposed to this runtime can allocate memory."""

from __future__ import annotations

import os
import sys


def main() -> int:
    configured = str(os.getenv("CUDA_VISIBLE_DEVICES") or "").strip()
    if not configured:
        print("[cuda-preflight] CUDA_VISIBLE_DEVICES is not set", file=sys.stderr)
        return 78
    try:
        import torch

        if not torch.cuda.is_available() or torch.cuda.device_count() < 1:
            raise RuntimeError("no CUDA device is available to PyTorch")
        torch.cuda.init()
        value = torch.empty((1,), dtype=torch.uint8, device="cuda:0")
        value.fill_(1)
        torch.cuda.synchronize(0)
        name = torch.cuda.get_device_name(0)
        del value
        torch.cuda.empty_cache()
    except Exception as exc:
        print(f"[cuda-preflight] device={configured} failed: {exc}", file=sys.stderr)
        return 75
    print(f"[cuda-preflight] device={configured} ready name={name}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
