# HTTP API

The FastAPI service defaults to `http://127.0.0.1:8101`. The dashboard normally
uses a reverse-proxied `/llm-manager-api` prefix. Interactive OpenAPI is available
at `/docs` and the machine-readable contract at `/openapi.json`.

There is no application authentication. Keep this API within a trusted boundary.

## Conventions

- Request and response bodies are JSON unless an endpoint is a simple GET.
- Validation errors use `422`; unknown resources use `404`; incompatible state or
  conflicts generally use `409`; unavailable optional functionality uses `503`.
- Resource-manager mutations return `503` with code
  `RESOURCE_MANAGER_DISABLED` while its persisted control is OFF.
- Timestamps are UTC ISO-8601 strings.
- Client-generated idempotency IDs should be stable across retries.
- The browser/API never needs a provider or Hugging Face token in a request body.

## Health and discovery

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | API health and local lane reachability |
| GET | `/ready` | config/runtime migration readiness; `503` on failure |
| GET | `/system` | host load, memory, and disk |
| GET | `/vram` | NVIDIA GPU memory/activity telemetry |
| GET | `/components` | cached authoritative component states and available capabilities |
| POST | `/components/refresh` | start asynchronous installation/runtime re-probe |
| GET | `/components/{component_id}` | one component state |
| GET | `/backends` | backend probes, readiness metadata, and installed backend list |

Component states are `checking`, `not_installed`, `installed_unconfigured`,
`available`, `incompatible`, or `broken`.

## Managed component installs and model downloads

| Method | Path | Purpose |
|---|---|---|
| POST | `/components/{component_id}/install` | queue one allowlisted pinned install |
| GET | `/component-jobs` | list install/download jobs; optional `kind`, `limit` |
| GET | `/component-jobs/{job_id}` | one job; `include_log=true&lines=200` adds a redacted tail |
| POST | `/component-jobs/{job_id}/cancel` | cancel live child process group owned by this API |
| POST | `/component-jobs/{job_id}/retry` | create a new attempt for a terminal job |
| POST | `/models/downloads` | queue immutable Hugging Face snapshot download |
| GET | `/models/downloads` | list model download jobs |

Install request:

```json
{"acknowledge_unattended_install": true}
```

Model download request:

```json
{
  "repo_id": "owner/model",
  "revision": "0123456789abcdef0123456789abcdef01234567",
  "local_name": "owner-model-q4",
  "include_patterns": ["*.gguf", "*.json", "tokenizer*"]
}
```

Git-backed catalog components require a full pinned SHA. Managed work never
overwrites an existing destination. Job statuses are `queued`, `running`,
`cancelling`, `completed`, `failed`, `cancelled`, and `interrupted`.

## Local models and slots

| Method | Path | Purpose |
|---|---|---|
| GET | `/models` | slot-filtered model choices, active links, metadata, settings, endpoints, installed backends |
| GET | `/inspect` | inspect all local model directories |
| GET | `/inspect/{model_name}` | inspect one path-safe local model |
| POST | `/switch` | transactional switch; model may remain unloaded when `bounce=false` |
| POST | `/models/load` | switch and require exact-model readiness |
| POST | `/models/unload` | unload/stop a slot and report real/no-op outcome |
| POST | `/bounce/{mode}` | restart slot process |

Example load:

```json
{
  "mode": "chat",
  "model_dir": "Qwen-model-folder",
  "backend": "llamacpp",
  "lifecycle_mode": "auto",
  "bounce": true,
  "max_seq_len": 8192,
  "llama_cpp_parallel": 1,
  "llama_cpp_fit": "off",
  "gpu_device": 0,
  "readiness_timeout_seconds": 90
}
```

`mode` is `chat`, `intent`, `small`, or `embed`. `backend` is one of the catalog
backends currently available on the host. `lifecycle_mode` is `legacy`, `auto`,
or `native`.

## Engine and companion control

| Method | Path | Purpose |
|---|---|---|
| GET | `/engines/status` | all slot and installed companion states |
| POST | `/engines/{mode}/{action}` | `start`, `stop`, or `restart` slot |
| POST | `/engines/solo/{mode}` | start one local slot after stopping peers |
| GET | `/engines/{mode}/logs` | journal tail |
| GET/POST | `/engines/tgw-webui/status`, `/engines/tgw-webui/{action}` | standalone TGW |
| POST | `/engines/tgw-webui/config` | port/bind/public URL |
| GET | `/engines/tgw-webui/logs` | journal tail |
| GET/POST | `/engines/sillytavern/status`, `/engines/sillytavern/{action}` | SillyTavern |
| POST | `/engines/sillytavern/config` | port/bind/public URL |
| GET | `/engines/sillytavern/logs` | journal tail |
| GET/POST | `/engines/openclaw/status`, `/engines/openclaw/{action}` | OpenClaw |
| GET | `/engines/openclaw/logs` | journal tail |
| POST | `/engines/version-check` | refresh companion update evidence |

Actions fail when their catalog component is not available or the systemd unit is
not loaded.

## Resource manager control and visibility

All paths in this section use the `/resources` prefix.

| Method | Path | Purpose |
|---|---|---|
| GET | `/resources/status` | manager, automation, worker, queue, allocation summary |
| GET | `/resources/control` | persisted OFF/ON state and compare-and-swap version |
| PUT | `/resources/control` | enable/disable with `expected_version`, actor, reason |
| GET | `/resources/registry` | versioned workload/runtime registry |
| GET | `/resources/topology` | GPU and host topology |
| POST | `/resources/discover` | passive runtime/device discovery |
| POST | `/resources/reconcile` | reconcile durable/observed state (enabled only) |
| POST | `/resources/scheduler/tick` | explicit scheduling tick (enabled only) |
| GET | `/resources/requests` | list requests |
| POST | `/resources/requests` | create idempotent request |
| GET | `/resources/requests/{id}` | request, allocation, and lease |
| POST | `/resources/requests/{id}/plan` | dry-run/execute planning contract |
| POST | `/resources/requests/{id}/cancel` | request cancellation |
| POST | `/resources/requests/{id}/heartbeat` | renew fenced lease |
| POST | `/resources/requests/{id}/complete` | complete and release |
| POST | `/resources/requests/{id}/fail` | fail and release |
| POST | `/resources/requests/{id}/resume` | resume eligible interrupted request |
| GET | `/resources/allocations` | allocation list |
| GET | `/resources/events` | audit/lifecycle events |
| GET/POST | `/resources/profiles` | list/create resource profiles |
| POST | `/resources/profiles/benchmarks` | schedule controlled benchmark |
| GET/POST | `/resources/profiles/{id}/measurements` | measurement evidence |
| POST | `/resources/profiles/{id}/promote-controlled` | approve controlled profile |
| GET/POST | `/resources/runtimes` | runtime instances |
| POST | `/resources/runtimes/{id}/pin` | protect runtime from automation |
| POST | `/resources/runtimes/{id}/unpin` | remove pin |
| POST | `/resources/runtimes/{id}/unload` | unload an idle managed runtime; rejects disabled manager, pinned/busy runtimes, and active or quarantined allocations |
| POST | `/resources/devices/{id}/state` | administrative device state |

Control example:

```json
{
  "manager_enabled": false,
  "expected_version": 3,
  "changed_by": "operator",
  "reason": "Reserve GPUs for manual project work"
}
```

## Routed inference

| Method | Path | Purpose |
|---|---|---|
| POST | `/router/chat` | normalized chat route |
| POST | `/router/research` | strict OpenAI hosted web research with source URLs |
| POST | `/router/completions` | normalized completions route |
| POST | `/router/embed` | normalized embedding route |
| POST | `/router/route-test` | resolve chain without provider inference |
| GET | `/router/health` | router/config health |
| GET | `/router/last-decisions` | recent decisions |
| GET | `/router/decision-traces` | compact typed fallback traces |
| GET | `/router/usage-summary` | request/token usage |
| GET | `/router/budget-state` | budget/spend state |
| GET | `/router/queue-state` | OpenRouter free queue |
| GET | `/router/fallback-stats` | fallback/error aggregates |

The normalized request contracts, provider/model preferences, tier examples, and
response shapes are in [External integration](guides/EXTERNAL_INTEGRATION.md).

## Provider governance

| Method | Path | Purpose |
|---|---|---|
| GET/PUT | `/providers/models` | read/validate/apply catalog |
| POST | `/providers/models/rollback` | last-good rollback |
| GET | `/providers/models/curated-summary` | flattened operator rows |
| POST | `/providers/models/curated-entry` | targeted allowlist/priority update |
| GET/PUT | `/providers/policies` | read/validate/apply policies |
| POST | `/providers/policies/rollback` | last-good rollback |
| POST | `/providers/policies/test` | effective policy dry run |
| GET | `/providers/state` | health/cooldown/runtime state |
| POST | `/providers/state/provider-model-flags` | manual review/quarantine flags |
| POST | `/providers/openrouter/refresh` | upstream catalog metadata refresh |
| POST | `/providers/openrouter/discover-free` | discovery/ranking/smoke pipeline |
| GET | `/providers/openrouter/free-candidates` | candidate lifecycle evidence |
| GET | `/providers/openrouter/rate-limit-state` | limiter/queue diagnostics |
| GET | `/providers/retention-state` | retention/audit summary |

Governance documents are schema-versioned and writes use optimistic versioning,
validation, audit history, and last-good snapshots.

## Evaluation

| Method | Path | Purpose |
|---|---|---|
| POST | `/router/evaluate/local` | synchronous suite run |
| POST | `/router/evaluate/local/async` | durable priority queue run |
| GET | `/router/evaluation-queue-state` | queue/workers/caps |
| POST | `/router/evaluation-queue/{run_id}/cancel` | cancel queued/cooperative run |
| GET/PUT/DELETE | `/router/evaluation-suites/...` | suite lifecycle |
| POST | `/router/evaluation-suites/{name}/{version}/rerun` | rerun saved suite |
| GET | `/router/evaluations` | filter/list runs |
| GET | `/router/evaluations/{run_id}` | complete run |
| GET | `/router/evaluations/{run_id}/report` | summary/recommendations |
| GET | `/router/evaluations/{run_id}/compare-compact` | judge-friendly artifact |
| GET | `/router/evaluation-summary` | recent summaries |
| GET | `/router/lane-sufficiency-report` | cheaper-sufficient lane evidence |
| GET | `/router/evaluation-worker-config` | execution caps/settings |
| GET | `/router/evaluation-schedule` | automated schedule status |
| POST | `/router/evaluation-schedule/{job_name}/run` | run approved scheduled job now |

See [Evaluation](EVALUATION.md) for scoring and promotion rules.

## Training and conversion jobs

Legacy training/conversion entrypoints remain under `/jobs`; only allowlisted job
kinds are accepted. Cancellation uses process identity verification.

Managed EXL2 and EXL3 endpoints:

```text
POST /conversions/exl2
GET  /conversions/exl2/jobs
GET  /conversions/exl2/jobs/{job_id}
GET  /conversions/exl2/artifacts
GET  /conversions/exl2/artifacts/{artifact_id}

POST /conversions/exl3
GET  /conversions/exl3/jobs
GET  /conversions/exl3/jobs/{job_id}
GET  /conversions/exl3/artifacts
GET  /conversions/exl3/artifacts/{artifact_id}
```

Runtime job recovery reconciles persisted PIDs against boot ID, process start
ticks, and command identity. It never kills a process based only on a stale PID.
