# Documentation index

## Start here

- [README](../README.md) — architecture, safety defaults, quick start, and feature map
- [Installation](guides/INSTALLATION.md) — clean-host install, bootstrap, optional components, and acceptance checks
- [User guide](guides/USER_GUIDE.md) — dashboard and day-to-day workflows
- [CLI/operator guide](CLI_GUIDE.md) — commands, systemd, diagnostics, and recovery
- [Security](SECURITY.md) — trust boundary, secrets, paths, processes, and browser safety

## Product contracts

- [HTTP API](API.md) — canonical endpoint groups and examples
- [Model hosting](MODEL_HOSTING.md) — backend/task/format matrix and selection rules
- [Resource manager](guides/RESOURCE_MANAGER.md) — persistent OFF/ON control, scheduling, profiles, and Creative Studio behavior
- [Evaluation](EVALUATION.md) — suite, scoring, judge, schedule, and promotion behavior
- [External integration](guides/EXTERNAL_INTEGRATION.md) — routed inference and evaluation for client projects
- [Logging](LOGGING.md) — structured logs and managed job logs

## Engines and companions

- [Engine/model filesystem layout](guides/RB-ENGINES-LAYOUT.md)
- [TGW](tgw.md)
- [SillyTavern](sillytavern.md)
- [OpenClaw operations](openclaw.md)
- [OpenClaw ecosystem integration plan](openclaw_integration.md)
- [Machine-wide manager design](model-manager.md) — detailed design authority and future invariants; implementation status is summarized at the top

## Planning authority

- [Roadmap](plans/ROADMAP.md) — current delivered phases and remaining priorities
- [Checklist](plans/CHECKLIST.md) — reviewable active backlog
- [Evaluation v2 proposal](plans/EVALUATION_V2_PLAN.md) — model/prompt test library, reliable grading, budgets, and evidence-based promotion; awaiting approval
- [Design decisions](plans/DESIGN_DECISIONS.md)
- [Technology watch](plans/TECH_WATCH.md)

`plans/NEXT_PUSH.md` is a dated delivery log and next-review handoff, not a second
roadmap. Detailed backend/conversion plans are retained as design history; their
unchecked boxes are not authoritative unless copied into the current checklist.

## Evidence and history

- `reviews/` contains dated code/host reviews.
- `reports/` contains dated test, recovery, evaluation, and model evidence.
- `plans/retired/` contains completed or superseded plans.
- `TODO/` contains historical workflow notes awaiting retirement or promotion.

Current code/config/API behavior wins over a dated report. When behavior changes,
update the narrowest canonical guide, this index if navigation changes, and the
roadmap/checklist only when delivery status or priority changes.
