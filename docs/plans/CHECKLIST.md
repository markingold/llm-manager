# Active checklist

Last reviewed: 2026-08-23. This is the actionable backlog; dated reports and old
plan checkboxes are not backlog authority.

## Beta blockers / high value

- [ ] Add authentication/authorization with separate inference and privileged
  lifecycle/governance/setup roles. The user has explicitly deferred this; keep
  loopback/trusted-proxy deployment mandatory meanwhile.
- [ ] Run a sustained Creative Studio integration soak with real image and video
  queues, forced idle-LLM drain/restore, cancellations, API restart, engine crash,
  and telemetry degradation; promote only measured resource profiles.
- [ ] Establish automated SQLite backup, integrity-check, retention, and tested
  restore procedures for runtime/evaluation/resource/job state.
- [ ] Validate the generic packaged systemd assets on a genuinely fresh Linux GPU
  host, including service account permissions, CUDA/CMake compilation, Node 22,
  optional unit activation, and reverse proxy behavior.
- [ ] Add an OpenAI-compatible `/v1` compatibility gateway for clients such as
  OpenClaw that cannot call the normalized `/router/*` contracts directly.

## Production hardening

- [ ] Expand component installer integration tests with local fixture Git repos,
  fake package managers, cancellation escalation, atomic promotion, disk failure,
  and concurrent multi-process submit attempts.
- [ ] Add model-download size estimation/preflight from Hugging Face metadata and
  resumable/recoverable staging without weakening immutable revision validation.
- [ ] Add an explicit reviewed update/rollback workflow for managed components;
  retain the current no-overwrite/no-uninstall default until that design lands.
- [ ] Raise the aggregate coverage floor progressively above 30%, prioritizing
  provider adapters, lifecycle fault paths, managed jobs, and resource lifecycle
  adapters instead of low-value line coverage.
- [ ] Add long-run scheduler fairness/anti-thrash metrics and alerts for queued
  deadlines, repeated drain/restore, lease expiry, and stale profiles.
- [ ] Add database and model/component storage capacity alerts.
- [ ] Add proxy-level request-size, rate, and timeout policy for privileged and
  evaluation endpoints.

## Model/backend maturity

- [ ] Complete host traffic/soak validation of pinned TabbyAPI before marking it
  available by default; decide its long-term EXL2/EXL3 role.
- [ ] Grow authoritative model capability metadata for tool use, structured output,
  vision/audio, context limits, and backend/version-specific constraints.
- [ ] Add more promoted local embedding/reranking checkpoints and project-level
  quality/latency evidence.
- [ ] Run base-model-aware LoRA serving end-to-end across vLLM base load, adapter
  activation, exact identity readiness, evaluation, unload, and rollback.
- [ ] Benchmark single-GPU versus tensor-parallel LLM placement on dual 3090s and
  encode only measured eligibility rules.

## Evaluation and provider quality

- [ ] Build more public reusable suite templates and project onboarding examples
  for structured output, tools, RAG, classification, safety, and long context.
- [ ] Add judge calibration sets, inter-judge agreement reports, and periodic human
  spot checks to detect evaluator drift.
- [ ] Add statistical confidence/change significance to automatic free-model
  promotion so small noisy differences cannot rotate defaults.
- [ ] Add provider outage/price-change simulations covering the complete fallback
  chain and budget exhaustion.
- [ ] Add export/import for sanitized evaluation suites and reports.

## Documentation and usability

- [ ] Record a clean-host installation video or screenshot walkthrough after the
  fresh-host gate passes.
- [ ] Add dashboard confirmation/detail views for systemd activation instructions
  tailored to each installed component.
- [ ] Decide whether historical `app/src` training utilities should move to a
  separate package/archive after their supported replacements are complete.

## Release gate

- [ ] all tests, lint, JS security tests, build, secret scan, source doctor,
  installed-wheel doctor, and clean bootstrap pass
- [ ] resource manager defaults OFF in a fresh database and remains OFF over restart
- [ ] disabling the manager causes no service, model, process, or GPU mutation
- [ ] unavailable components never appear as operational choices
- [ ] managed setup cannot overwrite paths or persist/expose secrets
- [ ] exact-model readiness rollback is verified on every supported backend
- [ ] backup/restore and incident recovery are rehearsed from written runbooks
- [ ] beta limitations and unauthenticated trust boundary are prominent
