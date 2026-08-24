# Component/setup/documentation beta review — 2026-08-23

## Scope

Evidence-based review of the persistent resource-manager control, local component
availability/install story, model downloads, clean-host deployment assets,
dashboard surfaces, packaging, tests, and canonical documentation.

## Baseline

- Branch: `feat/resource-toggle-components-docs`
- Resource manager live state before/after API-only rollout check: OFF
- Running companion/engine services and GPU memory were unchanged when the switch
  was introduced and the API restarted.
- Pre-change repaired baseline: 136 tests passing.

## Findings addressed

1. Resource automation had no durable operator kill switch.
   - Added SQLite control with optimistic version/audit fields, default OFF,
     enable grace, worker-init rollback, and lifecycle guards.
2. Backend rules and UI choices could drift from installed software.
   - Added a versioned authoritative component registry and availability-driven
     model/backend/companion choices.
3. Clean users had no bounded way to acquire supported engines/apps/models.
   - Added allowlisted immutable installs and pinned Hugging Face downloads with
     durable jobs, staging, atomic promotion, cancellation, retry, and redacted logs.
4. Optional companion unit presence was inferred from a non-empty unit name.
   - Service configuration now requires systemd `LoadState=loaded`; actions fail
     closed when the component/unit is unavailable.
5. Clean-host package validation omitted optional assets and prerequisites.
   - Doctor/bootstrap and wheel data now include the component catalog, Setup UI,
     optional units, schema checks, selected engines-root probes, and host
     prerequisite reporting.
6. Canonical docs described a TGW-only architecture, historical paths, and completed
   work as future plans.
   - Rebuilt README/index/API/CLI/install/user/security/resource/hosting/layout/
     companion/roadmap/checklist authority and marked historical plans explicitly.

## Safety properties verified in code/tests

- resource manager new database defaults OFF
- disabled admissions/lifecycle mutations return typed 503
- disable does not unload/stop current services
- immutable full Git pins required by catalog validation
- install/download targets are safe direct children of configured roots
- existing destinations are never overwritten
- cross-process duplicate active target jobs are prevented by SQLite index
- unfinished jobs become `interrupted` after API restart
- cancellation never signals a persisted PID
- managed job records contain no credentials and log tails redact secrets
- unavailable backends remove incompatible model choices
- stored dashboard markup remains escaped/text-only

## Validation

- `PYTHONPATH=. venv/bin/pytest -q`: 148 passed
- aggregate branch-aware coverage: 48.09%; configured gate: 30%
- `venv/bin/ruff check llm_manager tests`: pass
- `node --test tests/js/ui-core.test.mjs`: pass
- source deployment doctor against an empty engines root: pass, no optional backend
  or companion falsely reported available

## Remaining beta risks

- No application authentication/authorization; currently accepted by operator and
  mitigated only by loopback/trusted-network deployment.
- Generic units still need a genuinely clean GPU host validation with real service
  account ownership, Node/CUDA toolchains, install, activation, and generation.
- Managed install failure/cancel/promotion deserves deeper local-fixture integration
  and multi-process testing.
- Resource manager requires sustained real Creative Studio mixed-workload soak and
  fault injection before broad automatic enablement.
- SQLite backup/integrity/restore procedure is not yet operationalized.
- Coverage remains weakest in provider adapters and lifecycle/managed-job fault paths.

These risks are copied into the active checklist rather than left only in this
dated report.
