#!/usr/bin/env python3
"""Launch the managed SillyTavern checkout with bounded, explicit networking."""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import shutil
import sys


def _fail(detail: str) -> int:
    print(
        json.dumps({"event": "sillytavern_preflight_failed", "detail": detail}),
        file=sys.stderr,
        flush=True,
    )
    return 78


def _env_int(name: str, default: int) -> int:
    try:
        value = int(str(os.getenv(name, default)).strip())
    except ValueError:
        return default
    return value if 1 <= value <= 65535 else default


def main() -> int:
    engines_root = pathlib.Path(
        os.getenv("LLM_MANAGER_ENGINES_ROOT", "/srv/2bananas/engines")
    ).expanduser().resolve()
    parser = argparse.ArgumentParser(description="Launch SillyTavern for llm-manager")
    parser.add_argument(
        "--root",
        default=os.getenv("SILLYTAVERN_ROOT", str(engines_root / "SillyTavern")),
    )
    parser.add_argument("--port", type=int, default=_env_int("SILLYTAVERN_PORT", 8001))
    parser.add_argument(
        "--bind-host",
        default=os.getenv("SILLYTAVERN_BIND_HOST", "127.0.0.1"),
    )
    args = parser.parse_args()

    root = pathlib.Path(args.root).expanduser().resolve()
    try:
        root.relative_to(engines_root)
    except ValueError:
        return _fail(f"SILLYTAVERN_ROOT must be inside {engines_root}")
    if not 1 <= args.port <= 65535:
        return _fail("SILLYTAVERN_PORT must be between 1 and 65535")
    server = root / "server.js"
    if not server.is_file():
        return _fail(f"SillyTavern server.js was not found under {root}")
    node = str(os.getenv("SILLYTAVERN_NODE_BIN") or shutil.which("node") or "").strip()
    if not node or not pathlib.Path(node).is_file() or not os.access(node, os.X_OK):
        return _fail("a runnable Node.js executable was not found")

    bind_host = str(args.bind_host or "127.0.0.1").strip() or "127.0.0.1"
    loopback = bind_host.lower() in {"127.0.0.1", "localhost", "::1", "[::1]"}
    ipv4_host = "127.0.0.1" if bind_host.lower() == "localhost" else bind_host
    command = [
        node,
        str(server),
        "--port",
        str(args.port),
        "--listen",
        "false" if loopback else "true",
        "--browserLaunchEnabled",
        "false",
    ]
    if ":" not in ipv4_host:
        command.extend(["--listenAddressIPv4", ipv4_host])
    os.chdir(root)
    print(
        f"[launch-sillytavern] root={root} bind={bind_host}:{args.port}",
        flush=True,
    )
    os.execv(node, command)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
