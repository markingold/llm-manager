# Lite mode implementation plan

Status: in progress. Lite is a profile of the same project, not a separate fork.
The 2bananas path layout is supported on both hosts.

## Phase 1 — Mode and remote-only safety boundary

- [x] Introduce a startup setting `LLM_MANAGER_MODE=full|lite`, defaulting to full.
- [x] Expose mode/capabilities and skip local resource, component, job and companion startup in lite.
- [x] Block local lifecycle and setup API endpoints in lite, including direct calls.
- [x] Remove local lanes from routing, reject explicit local requests, and preserve free/paid constraints.
- [x] Permit remote evaluations and reject local candidates in lite.
- [x] Provide remote-only health/readiness without probing local units.
- [x] Test lite and full mode using isolated state, fake providers, and no real model starts.
- [x] Default evaluation scheduler autostart to off in lite to prevent unexpected paid benchmarks.

## Phase 2 — Lite dashboard and GCE deployment

- [x] Make dashboard navigation and controls capability-aware; offer router, evaluation and provider/budget governance. Mode settings are service-managed.
- [x] Provide a dedicated unprivileged GCE service unit, bootstrap/doctor profile, configuration and upgrade instructions.
- [x] Bind to loopback by default; document private networking or an authenticated gateway for GCE.
- [x] Exercise isolated clean-directory bootstrap and startup without engine units, GPUs, model directories or local secrets.
- [ ] Validate on a fresh GCE host with systemd, a protected gateway, real provider credentials and non-billed or explicitly approved requests.
- [ ] Exercise project routing, budgets, paid/free restrictions and recovery against the deployed environment.

## Phase 3 — Evaluation sharing and operational rollout

- [ ] Define a versioned minimal evaluation snapshot with provenance, expiration and integrity protection.
- [ ] Add manual export/import and optional authenticated HTTPS pull from the local authority.
- [ ] Independently recheck GCE account availability, free pricing and local policy; do not sync credentials, raw prompts, SQLite databases or spend records.
- [ ] Retain the last valid snapshot through outages; expose freshness, failures and qualified fallbacks.
- [ ] Keep expensive scheduled benchmarks on the local authority by default and GCE paid evaluation opt-in.
- [ ] Document per-installation budgets versus a shared provider account and require provider-side limits or a shared budget authority for an aggregate cap.
- [ ] Test stale/tampered/replayed snapshots, outages, recovery and different provider account permissions before GCE rollout.

Existing evaluation improvements in [EVALUATION_V2_PLAN.md](EVALUATION_V2_PLAN.md) are separate work. No phase automatically enables local model startup or deploys to GCE.
