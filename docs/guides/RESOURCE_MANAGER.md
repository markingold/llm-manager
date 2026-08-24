# Resource manager guide

## Status and default

The resource manager is an optional machine-wide scheduler. Its authoritative
state is stored in SQLite and defaults **OFF**. This is independent of process
autostart: `LLM_RESOURCE_MANAGER_AUTOSTART=1` permits the worker to run, but the
persisted control must also be enabled.

```bash
curl -sS http://127.0.0.1:8101/resources/control
```

While OFF:

- topology and runtime discovery remain available
- GPU history remains available
- request admission, planning, scheduler ticks, reconciliation, benchmark
  scheduling, drains, unloads, and restoration fail with
  `503 RESOURCE_MANAGER_DISABLED`
- request completion/release records may be updated without invoking lifecycle
  actions
- existing models and services are not stopped or changed

## Enable and disable

The dashboard asks for confirmation before enabling. API callers must supply the
current version for compare-and-swap safety:

```bash
curl -sS -X PUT http://127.0.0.1:8101/resources/control \
  -H 'Content-Type: application/json' \
  -d '{
    "manager_enabled":true,
    "expected_version":1,
    "changed_by":"operator",
    "reason":"Enable scheduled model and creative workloads"
  }'
```

Enabling performs passive discovery, waits the configured grace interval, and
starts the worker. If worker initialization fails, the control rolls back to OFF.
Disabling stops automation and records an audit event; it does not unload anything.

## Scheduling contract

Clients submit an idempotent request containing workload revision, shape,
priority, optional deadline/source job, and a client request ID. The broker:

1. validates the versioned workload definition
2. chooses a matching promoted resource profile or fails closed
3. computes VRAM/RAM/swap demand plus safety margin
4. selects a device set and checks durable reservations
5. drains only idle, explicitly preemptible conflicts
6. starts/reuses a runtime and verifies readiness
7. commits an allocation and fenced lease transactionally
8. returns the endpoint and fencing token

Active work is not preemptible. Unknown demand fails closed. Fencing tokens must
increase, and stale lease owners cannot reclaim a later allocation.

## Priorities

The registry defines policy, but the intended order is interactive work, then
normal batch/image work, then long video/benchmark work. Aging prevents indefinite
starvation. Pinning marks a runtime unavailable for automated preemption.

## Profiles and benchmarks

Profiles are keyed by workload/revision, runtime, exact model, normalized shape,
device count, and environment fingerprint. Measurements capture baseline, peak,
steady, release, latency/throughput, outcome, and telemetry confidence.

Controlled benchmark results require explicit promotion before admission uses
them. Production observations do not silently loosen capacity limits.

## Creative Studio behavior

Creative Studio owns image/video job semantics. LLM Manager owns physical
resource admission and runtime lifecycle decisions. The client must heartbeat a
lease, mark start/finish/failure, and preserve the source job ID.

Typical dual-3090 examples:

- An idle single-GPU chat runtime may be drained so a high-priority video runtime
  can use that card, while the other card keeps a small text lane available.
- Two independent image jobs can occupy separate cards when their promoted
  profiles fit safely.
- A two-GPU LLM or video workload is admitted only when its profile explicitly
  requires two devices and both reservations fit.
- If an LLM is actively serving, a video request waits; it is not killed.

## Operational checks

```bash
curl -sS http://127.0.0.1:8101/resources/status
curl -sS http://127.0.0.1:8101/resources/topology
curl -sS http://127.0.0.1:8101/resources/runtimes
curl -sS http://127.0.0.1:8101/resources/requests
curl -sS http://127.0.0.1:8101/resources/allocations
curl -sS http://127.0.0.1:8101/resources/events
```

If automation behaves unexpectedly, switch OFF first. Since OFF is non-destructive,
manual project work can continue while events, profiles, and lifecycle logs are
reviewed.

The full design and future invariants remain in [model-manager.md](../model-manager.md).
