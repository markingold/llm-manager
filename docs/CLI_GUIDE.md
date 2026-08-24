# CLI and operator guide

LLM Manager has two packaged commands:

- `llm-manager-api` — run the FastAPI control plane
- `llm-manager-deploy` — validate or bootstrap an installation

Model switching must use the canonical HTTP lifecycle. The old interactive model
switch/download scripts under `app/src` are historical training utilities and are
not supported operational entrypoints.

## Deployment commands

```bash
llm-manager-deploy doctor --asset-root . --engines-root /srv/2bananas/engines
llm-manager-deploy bootstrap --asset-root . \
  --home /var/lib/llm-manager \
  --config-dir /etc/llm-manager \
  --web-dir /usr/share/llm-manager/web \
  --systemd-dir /etc/systemd/system \
  --sudoers-dir /etc/sudoers.d \
  --run-dir /usr/share/llm-manager/run \
  --service-user llm-manager
```

Doctor is read-only except for a temporary SQLite migration test. Bootstrap skips
existing files and never runs `systemctl`.

## Service control

```bash
sudo systemctl status llm-manager-api.service
sudo systemctl restart llm-manager-api.service
journalctl -u llm-manager-api.service -n 200 --no-pager
```

Packaged slot instances:

```bash
sudo systemctl start llm-manager-engine@chat.service
sudo systemctl stop llm-manager-engine@intent.service
sudo systemctl restart llm-manager-engine@embed.service
journalctl -u llm-manager-engine@chat.service -n 200 --no-pager
```

This host may use `llm-a`, `llm-b`, `llm-c`, and `llm-embed` aliases instead. The
API's effective `SYSTEMD_LLM_*` variables are authoritative.

Optional companions are installed but not enabled by bootstrap:

```bash
sudo systemctl enable --now llm-sillytavern.service
sudo systemctl enable --now llm-openclaw.service
sudo systemctl enable --now llm-tgw-webui.service
```

Do not enable a unit until its Setup state is at least installed, its paths and
state directory are owned correctly, and `systemd-analyze verify UNIT` passes.

## API diagnostics

```bash
curl -fsS http://127.0.0.1:8101/ready
curl -sS http://127.0.0.1:8101/health
curl -sS http://127.0.0.1:8101/components
curl -sS http://127.0.0.1:8101/backends
curl -sS http://127.0.0.1:8101/engines/status
curl -sS http://127.0.0.1:8101/models
curl -sS http://127.0.0.1:8101/vram
```

Use `python -m json.tool` or `jq` locally for formatting; never paste responses
containing prompt/output data into an untrusted service.

## Transactional model switch/load

```bash
curl -sS -X POST http://127.0.0.1:8101/models/load \
  -H 'Content-Type: application/json' \
  -d '{
    "mode":"chat",
    "model_dir":"model-folder",
    "backend":"llamacpp",
    "lifecycle_mode":"auto",
    "bounce":true,
    "max_seq_len":8192,
    "gpu_device":0
  }'
```

The call does not succeed until the exact model identity is ready. A failure rolls
back link, backend, runtime settings, and service state. Inspect both the response
rollback object and the slot journal.

Unload:

```bash
curl -sS -X POST http://127.0.0.1:8101/models/unload \
  -H 'Content-Type: application/json' \
  -d '{"mode":"chat","lifecycle_mode":"auto"}'
```

The response distinguishes actual unload/stop from an already-unloaded no-op.

## Resource manager kill switch

Read first:

```bash
curl -sS http://127.0.0.1:8101/resources/control
```

Disable with the returned version:

```bash
curl -sS -X PUT http://127.0.0.1:8101/resources/control \
  -H 'Content-Type: application/json' \
  -d '{
    "manager_enabled":false,
    "expected_version":2,
    "changed_by":"operator",
    "reason":"Manual GPU work"
  }'
```

Disable is the first response to unexpected scheduling. It does not unload or stop
current work. Enable only after checking current processes, GPU use, requests,
allocations, pinned runtimes, and events.

## Managed components and downloads

```bash
curl -sS -X POST http://127.0.0.1:8101/components/llamacpp/install \
  -H 'Content-Type: application/json' \
  -d '{"acknowledge_unattended_install":true}'

curl -sS http://127.0.0.1:8101/component-jobs
curl -sS 'http://127.0.0.1:8101/component-jobs/JOB?include_log=true&lines=200'
curl -sS -X POST http://127.0.0.1:8101/component-jobs/JOB/cancel
curl -sS -X POST http://127.0.0.1:8101/component-jobs/JOB/retry
```

Interrupted jobs are not silently resumed after an API restart. Review the log and
retry. A failed version directory is never activated; incomplete staging data is
safe to inspect/remove only after confirming no job owns it.

## Engine recovery

1. Turn the resource manager OFF.
2. Capture `nvidia-smi`, `/engines/status`, `/components`, and relevant journals.
3. Stop only the affected slot.
4. Confirm its port owner and GPU process are gone.
5. Start one lane and wait for exact-model readiness.
6. Add remaining lanes sequentially.

Useful read-only commands:

```bash
nvidia-smi
ss -ltnp | rg ':(8101|8500|8501|8502|8503|7860|8001|18789)\b'
systemctl show llm-a.service -p LoadState -p ActiveState -p SubState -p MainPID
journalctl -u llm-a.service -n 250 --no-pager
```

Do not kill an arbitrary PID copied from old state. If a GPU process remains in
uninterruptible `D` state after its service stops, collect the process/driver logs
and reboot the host rather than repeatedly issuing signals.

## Provider recovery

Start with dry-run evidence:

```bash
curl -sS -X POST http://127.0.0.1:8101/router/route-test \
  -H 'Content-Type: application/json' \
  -d '{"task_type":"chat","strategy":"local_first","prompt":"route only"}'

curl -sS http://127.0.0.1:8101/router/decision-traces
curl -sS http://127.0.0.1:8101/providers/state
curl -sS http://127.0.0.1:8101/router/budget-state
```

Clear manual-review/quarantine flags only after identifying whether the cause was
authentication, quota, model removal, pricing change, or a transient provider
failure. Use targeted governance endpoints with the current document version;
avoid editing runtime SQLite by hand.

## OpenClaw pairing

Use the exact state/config paths from its systemd unit:

```bash
OPENCLAW_STATE_DIR=/var/lib/llm-manager/openclaw \
OPENCLAW_CONFIG_PATH=/var/lib/llm-manager/openclaw/openclaw.json \
node /srv/2bananas/engines/openclaw/openclaw.mjs devices list

OPENCLAW_STATE_DIR=/var/lib/llm-manager/openclaw \
OPENCLAW_CONFIG_PATH=/var/lib/llm-manager/openclaw/openclaw.json \
node /srv/2bananas/engines/openclaw/openclaw.mjs devices approve REQUEST_ID
```

The current host uses a different host-specific state path; see
[OpenClaw operations](openclaw.md).

## Test and build

```bash
PYTHONPATH=. venv/bin/pytest -q
venv/bin/ruff check llm_manager tests
node --test tests/js/ui-core.test.mjs
venv/bin/python -m build
venv/bin/python scripts/check_secrets.py
```

Do not run live load/generation tests in parallel with another project unless the
resource manager owns the workload or you have manually reserved the GPUs.
