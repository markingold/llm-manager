# Roadmap

Last consolidated: 2026-08-23.

## Delivered foundation

- Versioned configuration and SQLite runtime migrations.
- Durable provider/evaluation/resource/job state with atomic transactions.
- Curated local/OpenRouter/OpenAI routing, free-tier queue, fallbacks, budgets,
  decision traces, retention, and governance rollback.
- Production evaluation suites, deterministic gates, staged model judges,
  persistent schedules, free-model discovery/health checks, and sufficiency reports.
- llama.cpp, vLLM, TGW, and pinned TabbyAPI launch/readiness abstractions.
- Transactional exact-model switching with rollback and base-aware LoRA lifecycle.
- Real vLLM embedding lane and capability-fail-closed model selection.
- Durable job recovery and safe process identity/cancellation.
- Machine-wide dual-GPU resource broker contracts for text/image/video runtimes,
  profiles, requests, reservations, allocations, fenced leases, drain/restore,
  Creative Studio integration, telemetry, and dashboard history.
- Persistent resource manager kill switch, default OFF and non-destructive on disable.
- Versioned component catalog, availability-driven UI, pinned staged installs,
  pinned model downloads, durable job logs/cancel/retry, and clean-host assets.
- Packaged project, dependency locks, CI, coverage gate, secret scan, and deployment
  doctor/bootstrap.

## Phase A — beta safety gate

1. Preserve the current trusted-network deployment while authentication is deferred.
2. Complete fresh-host GPU installation/activation validation.
3. Establish and rehearse SQLite backup/integrity/restore.
4. Run real Creative Studio/resource-manager soak and fault campaigns with the
   kill switch as the rollback boundary.
5. Raise high-risk fault-path coverage.

## Phase B — client compatibility and ecosystem adoption

1. Add an authenticated, OpenAI-compatible `/v1` gateway for OpenClaw and common
   clients while preserving normalized internal router contracts.
2. Provide small client libraries/examples for resource leases, inference, and
   evaluation submission.
3. Move 2bananas projects onto central routing/evaluation one at a time with
   project policies and regression suites.
4. Implement the read-only OpenClaw operations and daily briefing phases described
   in [openclaw_integration.md](../openclaw_integration.md).

## Phase C — measured accelerator automation

1. Accumulate promoted image/video/text profiles across real production shapes.
2. Harden fairness, deadlines, anti-thrash, recovery, and degraded-telemetry policy.
3. Validate dual-card tensor parallel versus separate-card placement using measured
   throughput, latency, VRAM, and opportunity cost.
4. Enable the manager for increasingly broad windows only after evidence; OFF
   remains a supported static-operations mode.

## Phase D — backend and evaluation maturity

1. Finish TabbyAPI soak or retire it from operational availability.
2. Expand embedding/reranking, tool, structured-output, and multimodal metadata.
3. Calibrate model judges against human-labeled sets and add statistical promotion
   confidence.
4. Build reusable public evaluation suite templates and sanitized report exchange.

The itemized status and release gate live in [CHECKLIST.md](CHECKLIST.md).
