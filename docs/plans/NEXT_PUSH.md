# Delivery handoff — 2026-08-23

This file is a dated handoff. The active backlog is [CHECKLIST.md](CHECKLIST.md).

## Delivered in the resource-control/setup/documentation sequence

- Persistent SQLite-backed resource manager OFF/ON switch with optimistic version,
  audit metadata, enable grace, worker-init rollback, defense-in-depth lifecycle
  guards, and dashboard control. Default/current state is OFF.
- Passive resource discovery and GPU history continue while disabled; all automated
  placement/lifecycle paths fail closed.
- Versioned component registry now owns backend availability, formats, tasks,
  launchers, readiness, served identity, prerequisites, companion apps, tools, and
  immutable install pins.
- Model/backend/companion UI choices are availability-driven. Missing software is
  shown in Setup, not as a pretend operational control.
- Durable SQLite component/model job system with allowlisted commands, disk
  preflight, same-filesystem staging, revision verification, atomic stable-link or
  model-folder promotion, no overwrite, redacted private logs, retry, cancellation,
  and restart reconciliation to `interrupted`.
- Clean-host deployment assets include registry/config/static/run files and optional
  generic TGW, SillyTavern, and OpenClaw units. Doctor validates schemas, assets,
  supervision, prerequisites, and a selected engines root.
- Canonical installation, user, resource manager, security, CLI, API, hosting,
  companion, layout, roadmap, and index documentation refreshed.

## Validation evidence

- Python suite: 150 passed; aggregate coverage 48.21% (30% gate)
- Ruff: clean
- Node stored-XSS regression: pass
- Source deployment doctor with empty engines root: pass; optional backends correctly absent
- Resource manager live switch verified OFF without changing running services or GPU usage

Final packaging/install/deployed-API checks should be rerun after documentation is
committed because the wheel embeds the web and config asset set.

## Recommended next review choice

Choose among the current high-value packages:

1. Fresh-host GPU install and SQLite backup/restore release gate.
2. Creative Studio resource-manager soak/fault campaign.
3. Authenticated OpenAI-compatible gateway for OpenClaw/common clients.
4. High-risk managed-job/lifecycle integration coverage and coverage-floor raise.
