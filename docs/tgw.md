# TextGen WebUI / TGW

TGW is the compatibility backend for slot serving and an optional independent
WebUI/API. Slot launchers default to API-only. The standalone unit is separate so
one-off testing does not redefine chat/intent/small lifecycle.

## Detection and install

The authoritative component ID is `textgen`. Setup verifies `server.py`, a usable
Python runtime, and the catalog-pinned Git revision. A missing component can be
installed from the pinned registry source; existing directories are never changed.

After a managed install, review ownership and the packaged
`llm-tgw-webui.service`, run `systemctl daemon-reload`, and enable it only if the
standalone surface is desired.

## Slot lane

`run/launch_tgw.py` is invoked through `run/engine_launcher.py`. It receives the
slot alias, API port, context limit, and bind host. Startup guardrails handle known
stale TGW port owners and ExLlama extension locks within narrow identity/path
boundaries.

The readiness contract is `GET /v1/models`, and model switching verifies the
expected served identity.

## Standalone controls

```bash
curl -sS http://127.0.0.1:8101/engines/tgw-webui/status
curl -sS -X POST http://127.0.0.1:8101/engines/tgw-webui/start
curl -sS http://127.0.0.1:8101/engines/tgw-webui/logs
```

Configuration keys include `SYSTEMD_TGW_WEBUI`, `TGW_WEBUI_PORT`,
`TGW_WEBUI_BIND_HOST`, and `TGW_WEBUI_PUBLIC_URL`.

## Network policy

Clean-host assets bind standalone TGW to `127.0.0.1`. The current 2bananas host
intentionally keeps its standalone TGW service on `0.0.0.0` without authentication.
That exception should be protected by the host network/firewall and must not be
treated as the default for other installations.
