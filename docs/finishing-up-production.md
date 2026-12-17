# Finishing llm-manager for production

Status: proposed implementation plan

Reviewed: 2026-08-25

Scope: portability, extensibility, dependency stewardship, operations, and public
release readiness

## Executive recommendation

llm-manager should become a portable control plane with optional integration
packs and versioned deployment profiles. The current 2bananas installation should
be preserved as one first-class profile, not treated as the product-wide default.

The project should not vendor or fork every engine it can manage. Its responsibility
is narrower and more sustainable:

1. Declare which upstream versions are supported.
2. Pin the exact version installed by managed setup.
3. Detect and report upstream, compatibility, and security drift.
4. Test proposed upgrades before changing the supported pin.
5. Install upgrades side by side, verify them, and retain a rollback target.
6. Never silently upgrade an operator's running host.

That model keeps upstream ownership with llama.cpp, vLLM, TGW, TabbyAPI,
SillyTavern, OpenClaw, ExLlama, and future integrations while making llm-manager
responsible for the compatibility promises it publishes.

This is an additive productization effort. The existing chat/intent/small/embed
roles, dual-3090 placement, Creative Studio integration, companion controls,
provider routing, evaluations, and `/srv/2bananas` layout remain supported through
the `2bananas` profile. A portable default simply stops assuming that every clone
has those things.

## Non-negotiable compatibility contract

The following rules apply across all five phases:

- The current host is a regression target, not a migration test bed.
- Resource automation remains persistently OFF by default and disabling it remains
  non-destructive.
- Existing API routes and the four built-in role names remain available through a
  documented compatibility period.
- The current service names, ports, model roots, companion apps, Creative Studio
  runtimes, and dual-3090 policy remain expressible without custom code.
- Configuration migrations must be explicit, reversible where possible, and
  preceded by a backup of mutable state.
- A release may inspect the live host in read-only mode, but it may not restart,
  install, upgrade, unload, or re-place anything merely because new software was
  deployed.
- Managed installs remain allowlisted, staged, no-overwrite, secret-safe, and
  operator initiated.
- Missing integrations remain absent from operational selectors. They must never
  become fake or failed-open options.
- Remote-provider use remains policy- and budget-controlled.
- Every rollout must include an exact before/after snapshot of units, listeners,
  active model identities, resource-manager state, GPU memory, and routed
  readiness on the 2bananas host.

## Evidence-based current-state review

### What is already production-shaped

The project has a much stronger base than a typical personal control panel:

- `pyproject.toml` builds a wheel and source distribution and exposes real console
  entry points.
- Hashed API, development, and training dependency locks exist.
- CI runs tests, branch coverage, JavaScript security regression tests, lint,
  compilation, a secret scan, package builds, an installed-wheel import, doctor,
  and clean bootstrap.
- SQLite is the authority for high-churn runtime, evaluation, job, and resource
  state, with explicit schema migrations and restart reconciliation.
- Model switching verifies exact readiness and rolls back on failure.
- The resource broker has schemas, durable leases, fencing, profiles, lifecycle
  guards, reconciliation, and a persistent kill switch.
- The component registry has immutable source revisions, safe destinations,
  prerequisite checks, staged installs, atomic promotion, redacted logs,
  cancellation, retry, and availability-driven UI choices.
- Local, OpenRouter, and OpenAI routing is curated, capability-aware, budget-aware,
  evaluated, and observable.
- The documentation already covers operator workflows, security boundaries,
  hosting, evaluations, and resource behavior.

These are the product's durable center. They should be generalized, not replaced.

### Portability blockers found in the current tree

| Area | Evidence | Why it blocks a broad clone | Planned phase |
| --- | --- | --- | --- |
| Paths and identity | Production code, launcher scripts, example settings, and nominally generic units still default to `/srv/2bananas`; one top-level deployment embedding unit names `nova` and `www-data`. | A wheel or clone can install successfully but point at nonexistent or unauthorized locations. | 1 |
| Broken clone artifact | The repository tracks `text-generation-webui` as an absolute symlink to `/srv/2bananas/engines/text-generation-webui`. | It is immediately broken on another host and suggests vendored ownership that does not exist. | 1 |
| Hardware topology | The shipped resource registry describes two named RTX 3090s, fixed physical indices, fixed reserves, and fixed endpoints. | A zero-, one-, or differently numbered GPU host begins with a false topology. | 1–2 |
| Ecosystem coupling | Creative Studio services, A1111, several ComfyUI variants, WAN workers, and their systemd allowlists are in the shipped default resource registry and sudoers file. | Other users do not own these units; a portable default should not grant or attempt control over them. | 1–2 |
| Fixed role topology | Four roles and their ports are initialized at module import, and many routes use those globals directly. | Users cannot safely define a different lane set without editing code or carrying many environment overrides. | 1–2 |
| Configuration spread | Behavior is divided among environment variables, several JSON files, systemd environment files, active-model symlinks, and SQLite. | Precedence, ownership, validation, export, and migration are difficult for a new operator to reason about. | 1 |
| Monolithic API | `llm_manager/server.py` is approximately 14,700 lines and owns about 102 routes plus configuration, routing, evaluation, model operations, and job logic. | Host assumptions are hard to isolate; app-factory tests and third-party integrations are harder than they need to be. | 2 |
| Closed extension vocabulary | Component probes/installers and backend launch rules are validated but implemented as a fixed set of built-ins. | Adding an engine still requires changes to core Python rather than installing a constrained integration pack. | 2 |
| NVIDIA-only telemetry | The resource collector is centered on `nvidia-smi`, while the registry only models CUDA and CPU devices. | The project should either support other accelerators or clearly scope managed scheduling to Linux/NVIDIA while degrading gracefully elsewhere. | 2 |
| No component upgrade lifecycle | Managed setup refuses an existing install, has no upstream drift check, no supported-version window, no update transaction, and no rollback UI. | Pins make installs reproducible, but users cannot tell whether a reviewed newer pin exists or move to it safely. | 3 |
| Mutable external catalogs | Provider IDs, capabilities, context limits, and prices are checked in alongside local machine-specific conversion metadata. | Remote data can age independently, while a personal absolute model path is unsuitable as a public default. | 1 and 3 |
| Partial installer completion | A component can be installed but remain unconfigured until an operator separately installs or enables the matching unit. | A new user gets an accurate state, but not yet a complete guided setup. | 4 |
| Static deployment assets | Bootstrap copies generic units but does not render paths or create a full activation plan; several “generic” units remain host-specific. | A clean install still requires manual editing and systemd expertise. | 1 and 4 |
| Security boundary | The API includes privileged setup, governance, and lifecycle operations without application authentication. Loopback is the safe default, but reverse-proxy exposure is operator-dependent. | This is not a defensible broad-audience remote-management default. | 4 |
| Clean-host evidence | CI simulates an empty engine root but does not install real engines, activate services, or run on a GPU. Python 3.10 and Ubuntu are the only ordinary CI lane. | Supported platforms and dependencies are not proven end to end. | 4–5 |
| Repository hygiene | There is no root license, changelog, contribution guide, code of conduct, issue templates, dependency-update config, or release workflow. `diff.txt`, personal result history, training data, legacy `app/src`, and the absolute symlink need disposition. | GitHub users cannot confidently determine rights, support policy, maintained surfaces, or what is example versus personal history. | 1 and 5 |
| Release metadata | The package has a static `0.2.0` version and minimal project metadata, with no tagged publishing or provenance workflow. | Installation is buildable but not yet a dependable public release channel. | 5 |
| Coverage concentration | Aggregate coverage is about 48%, but provider adapters, managed install faults, and lifecycle adapters are materially weaker. | The most host-dependent failure paths carry the least regression evidence. | 2–5 |

The hard-coded-path scan found host assumptions across 29 code/config/service files
and about 90 fixed port references. Not every fixed port is a bug; the issue is that
they are defaults embedded in product code rather than values selected by a
profile. Host-specific files under a clearly named profile are acceptable.

### Upstream version snapshot

The component registry correctly pins immutable revisions. A read-only comparison
against upstream `HEAD` on 2026-08-25 found that llama.cpp, TGW, TabbyAPI,
OpenClaw, ExLlamaV2, and ExLlamaV3 had moved beyond the checked-in commit;
SillyTavern still matched. This is not evidence that those six pins are bad or
that they should be upgraded. TabbyAPI in particular is intentionally pinned for
EXL2 compatibility. It is evidence that manual observation will not scale.

“New upstream commit” and “update needed” must be different states:

- `current`: installed pin equals the supported pin.
- `upstream_available`: upstream moved, but llm-manager has not certified it.
- `candidate`: an automated pull request is under compatibility testing.
- `recommended`: a newer supported pin passed the required matrix.
- `security_required`: the installed version is affected by a reviewed advisory.
- `unsupported`: the installed version is outside the published support window.
- `held`: an upstream release is deliberately blocked with a documented reason.

### Product boundary for third-party projects

llm-manager should own its adapters, manifests, compatibility tests, install
transactions, and documentation. It should not claim to maintain third-party
source code or redistribute model weights by default.

| Artifact | Owner | llm-manager's responsibility |
| --- | --- | --- |
| Core API, router, evaluator, scheduler, UI | llm-manager | Build, secure, migrate, document, and support it. |
| Integration adapter and manifest | llm-manager or an external pack author | Define the constrained contract, supported versions, probes, commands, capabilities, and tests. |
| Engine/app source | Upstream project | llm-manager pins, installs, verifies, and reports compatibility; it does not silently fork upstream. |
| Python/Node transitive dependencies | Upstream package ecosystem plus the selected lock | Resolve reproducibly, scan, and refresh through reviewed dependency PRs. |
| Model weights | Model publisher and operator | Record repository, immutable revision, format, size, license acknowledgement, and local integrity; download only on request. |
| User ecosystem profile | Operator | Keep paths, units, devices, priorities, and project registrations local or share a sanitized profile intentionally. |
| Runtime state and secrets | Operator's host | Migrate, back up, redact, and never include in a profile or support bundle. |

## Target product architecture

The desired layering is:

```text
portable core
├── stable APIs, policy, evaluation, SQLite, safety, dashboard
├── integration contract and adapter loader
└── profile/config loader
    ├── portable empty profile
    ├── official examples (CPU, one NVIDIA GPU, multi-GPU)
    ├── optional engine/app integration packs
    └── 2bananas profile
        ├── current paths and systemd names
        ├── dual-3090 resource policy
        ├── Creative Studio runtimes
        └── current companion applications
```

The portable core must start and provide remote routing/evaluation even with no
local model engine. Local engine controls appear only after discovery or explicit
configuration. Resource scheduling appears only after a valid device/runtime
profile is selected and remains OFF until the operator enables it.

### Configuration precedence

Use one typed settings loader with explicit provenance. Recommended precedence,
from lowest to highest, is:

1. Safe package defaults: loopback API, no local engines, no privileged lifecycle,
   resource manager OFF.
2. A selected versioned profile.
3. The operator's versioned configuration directory.
4. Secret references and process environment for deployment-time overrides.
5. Explicit mutable runtime choices stored in SQLite.

The API and `doctor` should show the effective value and source layer for every
non-secret setting. Collection merging must be schema-aware and keyed by stable
IDs; an undocumented generic JSON deep merge is too ambiguous for runtimes,
devices, and workloads.

Recommended locations:

- Rootless: XDG config/data/state/cache directories.
- System service: `/etc/llm-manager`, `/var/lib/llm-manager`,
  `/var/cache/llm-manager`, and an operator-selected engine/model root.
- Existing host: retain `/srv/2bananas` through the `2bananas` profile.

### Integration contract

Each integration pack should declare, under a versioned schema:

- identity, display name, upstream repository, license link, and maintainers;
- supported operating systems, accelerators, architectures, Python/Node/CUDA
  constraints, and conflicting components;
- discovery probes that are read-only, bounded, and secret-free;
- capabilities, model formats, tasks, context constraints, and served-model
  identity rules;
- install source, immutable revision or package version, hashes where available,
  disk estimate, dependency lock, and build recipe;
- externally managed and manager-installed modes;
- launch, readiness, drain, unload, stop, and rollback contracts;
- allowed paths, units, endpoints, environment keys, and secret references;
- smoke and compatibility tests;
- update channel, support window, hold reason, and last-reviewed timestamp.

The core may ship official built-ins, but third-party packs should not receive
arbitrary Python execution merely by placing a JSON file on disk. Start with a
declarative allowlisted command vocabulary. A future Python plugin API must be an
explicit trusted-code installation with version compatibility and signature
expectations.

### Project onboarding contract

Other local projects should integrate without knowing engine paths or provider
keys. A project registration should contain a stable `project_id`, allowed API
surfaces, default routing/evaluation policy, optional resource workload types,
and callback/lease behavior. It must not contain secrets or executable commands.

The built-in chat/intent/small/embed roles remain compatibility aliases. New
profiles may define additional logical lanes without expanding hard-coded globals.
External projects should call versioned inference, evaluation, and resource APIs
or small supported client libraries—not systemd and model servers directly.

## Five-phase implementation plan

### Phase 1 — Extract a portable core and preserve the 2bananas profile

**Goal:** A clean clone contains no active assumptions about the operator's paths,
GPUs, projects, units, ports, models, or public URLs, while the current host renders
the same effective configuration it uses today.

#### Work checklist

- [ ] **P1-01 — Record the 2bananas golden baseline.** Add a redacted snapshot
  fixture covering effective configuration, route/lane IDs, unit names, ports,
  component states, resource topology, policy, and service/GPU state invariants.
- [ ] **P1-02 — Create versioned profiles.** Add `portable`, `2bananas`,
  `nvidia-single-gpu-example`, and `nvidia-multi-gpu-example` profiles with JSON
  Schema validation and explicit profile schema versions.
- [ ] **P1-03 — Move host-only assets.** Relocate current host units, Apache
  fragments, Creative Studio runtime definitions, personal URLs, and `/srv`
  defaults under the `2bananas` profile without changing installed live files.
- [ ] **P1-04 — Make package defaults empty and safe.** No devices, engine slots,
  external runtimes, companions, or systemd privileges should be assumed by the
  portable profile. Remote-provider configuration may remain available but
  disabled until credentials/policy are supplied.
- [ ] **P1-05 — Centralize typed settings.** Replace import-time path/port globals
  with a `Settings` object and app factory. Expose configuration provenance and
  validation errors through doctor and a read-only API.
- [ ] **P1-06 — Define standard paths.** Support XDG rootless paths and FHS system
  paths, while allowing the current `/srv/2bananas` roots through profile data.
- [ ] **P1-07 — Make all shipped units renderable.** Generate systemd units from
  validated settings/environment files; remove embedded users, groups, project
  checkout paths, engine roots, and fixed `ReadWritePaths` from generic assets.
- [ ] **P1-08 — Separate examples from mutable catalogs.** Ship generic provider
  examples without personal conversion artifacts or absolute paths. Add import
  and export for sanitized local catalog entries.
- [ ] **P1-09 — Clean clone-only artifacts.** Remove the tracked absolute TGW
  symlink and `diff.txt`; classify `app/src`, training datasets, model reports,
  editor/agent metadata, and historical fixups as supported examples, sanitized
  history, a separate archive, or ignored local data.
- [ ] **P1-10 — Add a non-mutating migration preview.** `llm-manager-deploy
  migrate-plan` should show source, destination, schema changes, backups, service
  impact, and rollback before any write.
- [ ] **P1-11 — Preserve old configuration.** Implement explicit migrations from
  the current environment/JSON layout into the `2bananas` profile plus local
  overrides; never infer a portable profile over an existing configured host.
- [ ] **P1-12 — Document supported scope.** Initially promise Linux system service
  and rootless operation, NVIDIA scheduling where `nvidia-smi` works, and graceful
  no-GPU/remote-only operation. Treat WSL2 and other accelerators as separately
  tested support claims, not implications.

#### Phase 1 acceptance gate

- [ ] A fresh clone can run doctor, start the API, use remote routing if configured,
  and render the dashboard without `/srv/2bananas`, systemd, NVIDIA, or any engine.
- [ ] Searching portable source/config/deployment assets finds no personal path,
  user, service, domain, model artifact, or Creative Studio assumption.
- [ ] Applying the `2bananas` profile produces an effective-config snapshot equal
  to the golden baseline.
- [ ] A preview and API-only rollout on the current host changes no unit state,
  listener, model identity, GPU allocation, or resource-manager state.
- [ ] Configuration export is deterministic and secret-free; import validates
  schema and reports all changes before applying them.

### Phase 2 — Make integrations, lanes, and local projects extensible

**Goal:** Users can connect existing engines/apps or install supported ones without
editing core code, and unrelated local projects can use stable APIs rather than
sharing the author's filesystem assumptions.

#### Work checklist

- [ ] **P2-01 — Split the API monolith.** Move configuration, components, model
  lifecycle, providers, evaluations, resources, companions, and legacy endpoints
  into injected service modules and routers with no behavior change.
- [ ] **P2-02 — Version the public API.** Establish `/api/v1` contracts and a
  deprecation policy. Retain current route aliases for at least one documented
  minor-release window and report their replacement in response headers/logs.
- [ ] **P2-03 — Formalize integration-pack schemas.** Validate manifests, adapter
  API versions, installer vocabulary, probes, capabilities, lifecycle actions,
  secret references, support metadata, and update metadata.
- [ ] **P2-04 — Convert built-ins into packs.** Move llama.cpp, vLLM, TGW,
  TabbyAPI, SillyTavern, OpenClaw, Hugging Face, ExLlama, and Creative Studio
  definitions behind the same contract used by a new integration.
- [ ] **P2-05 — Support three ownership modes.** Each component may be
  `external-observe`, `external-control`, or `manager-installed`. Discovery never
  grants control; lifecycle privileges require an explicit allowlisted binding.
- [ ] **P2-06 — Add bounded discovery.** Detect likely executables, virtual
  environments, model roots, OpenAI-compatible endpoints, systemd units, and GPU
  devices. Present candidates for confirmation rather than silently adopting them.
- [ ] **P2-07 — Generalize lanes additively.** Keep chat/intent/small/embed aliases,
  but move lane identity, capabilities, backend, endpoint, unit, device policy,
  and visibility into a registry so profiles can add or omit lanes.
- [ ] **P2-08 — Make hardware identity stable.** Discover by GPU UUID and map to
  logical device IDs. Treat physical indices as runtime observations so PCI/CUDA
  reordering does not silently move a workload.
- [ ] **P2-09 — Add graceful provider fallbacks.** No-GPU and no-engine hosts must
  remain healthy if a remote provider is configured; local-only hosts must remain
  healthy without remote credentials.
- [ ] **P2-10 — Add project registration.** Provide schema-validated project IDs,
  inference/evaluation/resource permissions, policy defaults, and sanitized
  profile export/import.
- [ ] **P2-11 — Publish small clients and examples.** Support Python and plain HTTP
  examples for inference, evaluations, leases, cancellation, and recovery. Do not
  require clients to know provider keys, engine ports, or unit names.
- [ ] **P2-12 — Add an OpenAI-compatible gateway.** Provide the common `/v1`
  inference surface while preserving normalized internal router contracts and
  explainable policy decisions.
- [ ] **P2-13 — Add adapter conformance tests.** Every pack must pass discovery,
  unavailable, readiness, exact identity, timeout, crash, cancellation, drain,
  unload, rollback, and redaction fixtures applicable to its declared features.

#### Phase 2 acceptance gate

- [ ] Adding a fixture backend or companion requires a manifest/adapter package
  and tests, not changes to `server.py` or dashboard option lists.
- [ ] Zero-GPU, one-GPU, and two-GPU fake-host matrices pass using the same core.
- [ ] Missing, broken, incompatible, externally managed, and available components
  are distinguishable in CLI, API, and UI.
- [ ] Existing 2bananas callers pass contract tests against both legacy aliases
  and `/api/v1`.
- [ ] A sample unrelated project can register, route a request, submit an
  evaluation, acquire/release a resource lease, and recover after manager restart.

### Phase 3 — Establish dependency stewardship and safe updates

**Goal:** Upstream movement becomes visible and actionable without turning user
machines into unattended rolling-release systems.

#### Work checklist

- [ ] **P3-01 — Separate catalog from lock.** Maintain human-readable support
  metadata independently from an exact machine lock containing revisions,
  versions, hashes, dependency locks, compatibility set, and review date.
- [ ] **P3-02 — Add update sources.** Record whether each integration follows a
  GitHub release, tag, branch digest, PyPI release, npm release, or explicit hold.
  A raw default-branch commit is informational unless its integration policy says
  otherwise.
- [ ] **P3-03 — Automate native dependency PRs.** Configure Dependabot or an
  equivalent reviewed bot for Python requirements and GitHub Actions. Regenerate
  hash locks in CI-controlled pull requests.
- [ ] **P3-04 — Automate custom component watches.** Use a project-owned scheduled
  watcher or Renovate custom JSON manager for the exact Git revisions and packages
  in the component catalog. Open a report/PR; do not modify release pins directly
  on user hosts.
- [ ] **P3-05 — Encode holds.** Preserve the TabbyAPI EXL2-compatible revision with
  a machine-readable hold reason, upstream comparison source, expiry/review date,
  and required compatibility tests.
- [ ] **P3-06 — Create a compatibility matrix.** Record manager version, adapter
  version, engine version, Python/Node/CUDA/driver constraints, supported model
  formats, and last successful smoke/soak evidence.
- [ ] **P3-07 — Add update CI.** Candidate pins must build/install in isolated
  fixtures, pass adapter contracts, start a fake or real test service, verify exact
  model identity, and exercise rollback before they can become recommended.
- [ ] **P3-08 — Add scheduled hardware certification.** Use an opt-in self-hosted
  NVIDIA runner for the small curated engine/model matrix. Never expose production
  provider/model secrets to pull-request code.
- [ ] **P3-09 — Implement host update status.** Dashboard/API states must separate
  upstream movement, reviewed recommendation, security requirement, incompatibility,
  and deliberate hold. Alerts include evidence and release notes, not only a badge.
- [ ] **P3-10 — Implement side-by-side updates.** Install immutable versions under
  versioned directories, run preflight and readiness checks, atomically change a
  stable pointer, retain the previous version, and automatically roll back on
  failed verification.
- [ ] **P3-11 — Define data-aware rollback.** Component updates that change state
  formats require a backup, migration plan, compatibility declaration, and tested
  restore. Never imply code rollback also reverses an irreversible data migration.
- [ ] **P3-12 — Add component update policy.** Default to notify-only. Offer
  operator-approved `download`, `stage`, `promote`, and `rollback`; leave unattended
  promotion out of the first production release.
- [ ] **P3-13 — Track model provenance.** Save immutable model revision, selected
  files, size, hashes where practical, format, architecture, source license link,
  acknowledgement, and compatibility evidence. Model updates remain opt-in.
- [ ] **P3-14 — Track remote catalog freshness.** Provider prices, availability,
  context limits, and capabilities need source timestamps, refresh jobs, stale-data
  behavior, diff review, and rollback independent from engine releases.
- [ ] **P3-15 — Add supply-chain records.** Produce an SBOM for llm-manager and a
  dependency inventory for installed packs; scan Python/Node locks and reviewed
  component versions for known advisories and license changes.

#### Recommended update flow

```text
upstream release/commit
  -> scheduled discovery
  -> candidate PR and changelog
  -> isolated install + contract tests
  -> optional NVIDIA/model certification
  -> maintainer approval
  -> new supported lock in an llm-manager release
  -> host notification
  -> operator stages update
  -> readiness and compatibility verification
  -> atomic promotion or rollback
```

#### Phase 3 acceptance gate

- [ ] Every managed component has an upstream source, exact supported pin, update
  channel, hold policy, review timestamp, license link, and compatibility evidence.
- [ ] A scheduled run reports current, candidate, recommended, held, security, and
  unsupported states without changing any host.
- [ ] A fixture component can update successfully and can fail during fetch,
  install, smoke, promotion, and post-promotion readiness with no damaged stable
  install.
- [ ] The prior working component can be restored after API and host restarts.
- [ ] Secrets never enter catalogs, job payloads, logs, PR artifacts, SBOMs, or
  support bundles.

### Phase 4 — Complete onboarding, deployment, security, and operations

**Goal:** A new operator can install, configure, recover, and safely expose the
supported product without reverse-engineering the author's machine.

#### Work checklist

- [ ] **P4-01 — Build an onboarding CLI/wizard.** Add `init`, `discover`,
  `profile select`, `config validate`, `doctor`, `plan`, `apply`, `backup`,
  `restore`, and `support-bundle` workflows with dry-run as the default for
  privileged changes.
- [ ] **P4-02 — Guide existing-engine adoption.** Let users register a local path,
  executable, endpoint, or unit; show the exact inferred integration and ask for
  confirmation before adding it to a profile.
- [ ] **P4-03 — Finish managed installation.** Add download size estimation,
  resumable staging, cancellation cleanup, versioned install roots, smoke tests,
  generated service configuration, and an explicit activation plan.
- [ ] **P4-04 — Keep prerequisite ownership clear.** Detect drivers, CUDA, Python,
  Node, compilers, systemd, and disk capacity, but do not silently install kernel
  drivers or alter the host package manager. Link to platform-specific steps.
- [ ] **P4-05 — Generate least-privilege services.** Render users/groups, paths,
  environment files, writable directories, hardening, ports, and unit allowlists
  from validated configuration. Replace broad wildcard sudo rules with generated
  exact commands or a narrow privileged broker.
- [ ] **P4-06 — Support rootless and system modes.** Document capability
  differences. Rootless mode can observe and call external endpoints; system mode
  may control explicitly bound services.
- [ ] **P4-07 — Establish safe network modes.** Keep unauthenticated loopback as a
  simple supported mode. Require authentication and authorization before the
  portable product exposes privileged setup/lifecycle/governance endpoints beyond
  loopback; separate inference, evaluation, and operator roles.
- [ ] **P4-08 — Preserve the current trusted profile.** The 2bananas deployment may
  retain its explicitly selected proxy/trust behavior, but it must be identified
  as an operator exception rather than the portable default.
- [ ] **P4-09 — Publish generic proxy recipes.** Provide optional Caddy, nginx, and
  Apache examples using variables, WebSocket support, request limits, timeouts,
  TLS, and forwarded-header trust rules. Keep personal domains in the host profile.
- [ ] **P4-10 — Operationalize SQLite.** Add online-safe backup, integrity check,
  retention, restore rehearsal, migration failure recovery, and documented state
  compatibility across releases.
- [ ] **P4-11 — Add actionable observability.** Expose metrics and alerts for API
  health, dependency freshness, queue depth/age, lifecycle thrash, GPU telemetry
  confidence, disk pressure, failed updates, stale profiles, and backup age.
- [ ] **P4-12 — Produce a redacted support bundle.** Include versions, effective
  non-secret config/provenance, schema versions, component states, health, recent
  structured errors, and optional topology; exclude prompts, responses, tokens,
  model contents, and personal paths unless explicitly requested.
- [ ] **P4-13 — Write path-based user journeys.** Cover remote-only, existing
  llama.cpp, existing OpenAI-compatible server, one-GPU managed install, multi-GPU,
  companion apps, and an external image/video project.
- [ ] **P4-14 — Add uninstall boundaries.** The first release may support removal
  of manager-owned inactive versions only. Never delete external installs, models,
  mutable app data, or the active/rollback version without an explicit destructive
  plan and confirmation.

#### Phase 4 acceptance gate

- [ ] A fresh supported Linux VM can install the wheel, initialize rootless mode,
  configure a remote provider, route a request, upgrade llm-manager, and restore a
  backup by following only public documentation.
- [ ] A fresh NVIDIA host can select a profile, install one supported backend and
  model, render/activate services, generate a response, restart, upgrade, and roll
  back without editing repository files.
- [ ] A user with an existing OpenAI-compatible endpoint can adopt it without
  granting systemd or filesystem control.
- [ ] Non-loopback privileged endpoints cannot be enabled accidentally in the
  portable profile.
- [ ] Doctor explains every missing prerequisite and never reports an absent
  component as operational.

### Phase 5 — Public beta, release engineering, and maintainer sustainability

**Goal:** Publish a credible GitHub project with testable support claims,
reproducible artifacts, contributor guidance, and a release process maintainable by
one primary owner plus future contributors.

#### Work checklist

- [ ] **P5-01 — Choose and add a license.** Review third-party integration and
  example-data licenses before publishing. Package metadata must reference the
  selected license.
- [ ] **P5-02 — Add community health files.** Provide `CONTRIBUTING.md`,
  `CODE_OF_CONDUCT.md`, root `SECURITY.md`, support policy, issue forms, pull
  request template, architecture overview, and maintainer/review expectations.
- [ ] **P5-03 — Define release/version policy.** Use semantic versions, a
  changelog, supported-release window, deprecation policy, migration notes, and
  explicit compatibility/support tables.
- [ ] **P5-04 — Complete package metadata.** Add project URLs, license, classifiers,
  keywords, maintainers, tested Python versions, and OS scope. Confirm the desired
  PyPI distribution name before the first public upload.
- [ ] **P5-05 — Add CI matrices.** Test all supported Python versions, rootless
  startup, no-GPU behavior, generic Linux system assets, schema migrations, wheel
  and sdist installs, docs/links, API compatibility, and frontend behavior.
- [ ] **P5-06 — Add integration/fault matrices.** Use fixture Git repositories,
  fake package managers/systemd/endpoints, concurrent job processes, interrupted
  downloads, full disks, timeouts, stale PIDs, corrupt databases, and failed
  rollbacks. Raise coverage gates by risk area, not by padding lines.
- [ ] **P5-07 — Add hardware release gates.** Run opt-in smoke tests for each
  officially supported backend on a clean NVIDIA host and a separate golden
  2bananas regression. Record engine/model/revision evidence with the release.
- [ ] **P5-08 — Secure CI and releases.** Pin Actions by immutable digest, minimize
  permissions, scan dependencies/secrets/code, generate an SBOM, and attach build
  provenance/attestations to release artifacts.
- [ ] **P5-09 — Publish reproducibly.** Build both wheel and sdist from the release
  tag, verify their contents in isolated environments, use TestPyPI first, and use
  PyPI Trusted Publishing rather than a long-lived upload token.
- [ ] **P5-10 — Run staged betas.** Validate remote-only, existing-engine,
  manager-installed single-GPU, multi-GPU, and 2bananas profiles with volunteer
  users. Convert support findings into regression tests before widening claims.
- [ ] **P5-11 — Publish limitations honestly.** State supported hosts, accelerators,
  engines, authentication modes, known high-risk paths, model licensing
  responsibility, and what “experimental” means.
- [ ] **P5-12 — Establish release operations.** Document release checklist,
  rollback/yank procedure, security advisory process, upstream pin review cadence,
  stale integration policy, and how an integration becomes official or community
  maintained.
- [ ] **P5-13 — Cut the production candidate.** Require every gate below, publish
  signed artifacts and migration notes, then observe at least one full maintenance
  cycle—including an upstream dependency update—before declaring 1.0.

#### Phase 5 acceptance gate

- [ ] GitHub's community profile is complete and the repository has unambiguous
  license, support, security, and contribution terms.
- [ ] CI proves every published support claim; experimental integrations are
  labeled and excluded from the stable guarantee.
- [ ] Wheel and sdist install and run from outside a source checkout.
- [ ] A tagged release includes changelog, migrations, compatibility lock, SBOM,
  provenance, checksums, and rollback notes.
- [ ] At least one non-2bananas user completes each primary onboarding path.
- [ ] The 2bananas golden regression remains green and its live rollout remains
  non-disruptive.

## Master production checklist

This is the release-level tracker. Detailed implementation remains in the phase
checklists above.

### Portable behavior

- [ ] Fresh clone contains no active personal paths, symlinks, users, domains,
  models, services, GPU topology, or external-project assumptions.
- [ ] Remote-only, no-GPU, externally managed, one-GPU, and multi-GPU profiles are
  independently usable.
- [ ] Effective configuration is typed, versioned, explainable, exportable,
  secret-free, and migratable.
- [ ] Optional components remain invisible to operational controls until available.

### 2bananas preservation

- [ ] Current role names, routes, models, providers, companion controls, and
  Creative Studio contracts remain supported.
- [ ] Current `/srv/2bananas` paths and unit names live in the 2bananas profile.
- [ ] Resource Manager remains OFF by default and disable remains non-destructive.
- [ ] Every phase passes the before/after unit, listener, model, readiness, and GPU
  snapshot gate on the current host.

### Dependency stewardship

- [ ] Every official integration has an owner, source, license, supported pin,
  update source, compatibility evidence, hold policy, and review date.
- [ ] Python, Actions, custom Git pins, remote provider metadata, and model
  provenance have automated freshness checks.
- [ ] Update discovery is automatic; host promotion is explicit, transactional,
  verified, and reversible.
- [ ] Security-required and unsupported versions produce actionable alerts.

### Operations and safety

- [ ] Clean bootstrap, activation, backup, restore, upgrade, rollback, and support
  bundle are tested from public instructions.
- [ ] Rootless observation and system lifecycle control have clear privilege
  boundaries.
- [ ] Privileged non-loopback use is authenticated and authorized; localhost-only
  unauthenticated operation remains available.
- [ ] No installer, updater, profile, log, report, or support artifact leaks secrets
  or overwrites externally owned data.

### Public release

- [ ] License, community files, package metadata, changelog, versioning, security
  policy, issue templates, and release workflow are complete.
- [ ] CI and hardware evidence cover every stable support claim.
- [ ] Public artifacts include wheel, sdist, SBOM, checksums, and provenance.
- [ ] Non-author beta users complete the documented onboarding paths.
- [ ] One complete dependency-watch-to-safe-upgrade cycle is proven before 1.0.

## Implementation sequencing and branch safety

Each phase should use a dedicated feature branch and small reviewable commits.
Phase 1 should land before new backends or public installers because it creates the
portable boundary those features need. Within every phase:

1. Add characterization and compatibility tests first.
2. Introduce new schemas/loaders beside old behavior.
3. Provide read-only preview and migration output.
4. Validate on isolated temporary roots and packaged artifacts.
5. Validate the 2bananas profile without changing live state.
6. Roll out API-only when necessary, snapshot before/after, and keep Resource
   Manager OFF.
7. Enable new behavior only through an explicit operator action.
8. Retain rollback code and artifacts through at least the next release.

Do not combine profile extraction with an engine upgrade, service rename, port
change, model switch, GPU re-placement, or provider-policy change. Those are
independent risk dimensions and need separate evidence.

## Definition of production-ready

llm-manager is production-ready for a broad audience when a new user can install
it without this repository's source path, run it safely with none or any subset of
its optional integrations, understand every missing dependency, connect an
existing local ecosystem without editing core code, receive trustworthy update
advice, and perform a verified upgrade or rollback from public documentation.

It is production-ready for the author only if the same release continues to run
the established 2bananas stack with no loss of behavior and no surprise lifecycle
or resource mutation. Both conditions are required; portability cannot be achieved
by making the current installation a second-class legacy mode.

## External practice anchors

- GitHub documents native dependency discovery, alerts, review, and SBOM export in
  its [dependency graph guidance](https://docs.github.com/en/code-security/concepts/supply-chain-security/dependency-graph).
- Dependabot understands pip requirement manifests and GitHub Actions, while
  nonstandard component catalogs need a separate mechanism; see GitHub's
  [supported ecosystem reference](https://docs.github.com/en/code-security/reference/supply-chain-security/supported-ecosystems-and-manifests-for-dependency-scope).
- Renovate supports custom JSON/regex managers and Git-reference datasources for
  dependencies embedded in project-specific catalogs; see its
  [custom manager documentation](https://docs.renovatebot.com/modules/manager/regex/)
  and [Git refs datasource](https://docs.renovatebot.com/modules/datasource/git-refs/).
- PyPA recommends CI-based Trusted Publishing instead of long-lived PyPI upload
  tokens; see the [publishing workflow guide](https://packaging.python.org/en/latest/guides/publishing-package-distribution-releases-using-github-actions-ci-cd-workflows/).
- GitHub artifact attestations provide verifiable build provenance and can include
  SBOM attestations; see [artifact attestation guidance](https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations).

## Relationship to existing plans

This document is the production/productization roadmap. The detailed accelerator
design remains in [model-manager.md](model-manager.md), current operational backlog
items remain in [plans/CHECKLIST.md](plans/CHECKLIST.md), and delivered/future
feature direction remains in [plans/ROADMAP.md](plans/ROADMAP.md). During
implementation, accepted items from this plan should be copied into the active
checklist so there is still one day-to-day backlog authority.
