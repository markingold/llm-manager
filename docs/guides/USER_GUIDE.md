# User guide

## First login

Open the dashboard supplied by your administrator. Status should move from
`Loading…` to an API timestamp. If it does not, check `/ready`, the reverse proxy,
and `journalctl -u llm-manager-api.service`.

Visit **Setup** first. It distinguishes:

- `available`: installed, compatible, and operational
- `installed_unconfigured`: files exist but activation/config is incomplete
- `not_installed`: eligible for a pinned managed install when `installable` is true
- `incompatible`: detected version conflicts with the catalog pin
- `broken`: installed, but its entrypoint/runtime probe failed
- `checking`: the asynchronous probe has not completed

Only available backends are offered in model/backend dropdowns. Installed
companion cards appear in Operations; missing companions remain in Setup only.

## Model slots

The slots have different intended jobs:

- `chat`: general interactive generation
- `intent`: optional classification/routing model; empty by default is valid
- `small`: inexpensive local utility work
- `embed`: embeddings/reranking lane, normally vLLM

Choose a model and compatible backend, adjust context/GPU controls, then switch.
Switching is transactional: LLM Manager preserves the previous link/config,
restarts or performs a native load, polls readiness for the exact served model,
and rolls back if readiness never arrives.

`/models/load` requires a model to become ready. `/models/unload` reports whether
anything was actually loaded and does not claim success for a no-op.

## Component installs

Setup installation buttons use only the versioned allowlist. Review the exact pin
shown in the card and confirm. Follow the durable job in the same view. You can
cancel a live job, view a redacted log tail, or retry a terminal failed,
cancelled, or interrupted job.

Installation intentionally stops before service activation. An administrator
must review the unit/config and enable it. Updates and removals are manual because
the manager never overwrites an existing install.

## Model downloads

Enter:

1. a Hugging Face `owner/model` ID
2. the full 40-character commit SHA
3. a safe local folder name
4. optional comma-separated include globs

Private/gated downloads use the server's `HF_TOKEN`; the browser never submits
it. Completed folders appear in model lists only if their metadata indicates a
capability that an available backend can serve.

## Resource manager

The Resources view is useful while the manager is OFF: topology, runtime
discovery, profiles, events, allocations, and GPU history are read-only. GPU
history polls only while that tab is visible.

Enable the manager only when you want it to make placement/lifecycle decisions.
The confirmation starts a grace period. Disable it immediately if another project
must own the GPUs; disabling does not stop or unload current work. Details are in
[Resource Manager Guide](RESOURCE_MANAGER.md).

## Provider routing

Client projects should use `/router/chat`, `/router/completions`, or
`/router/embed`. A request can select a strategy/service tier and an allowed
provider/model preference. Explicit names still pass through catalog,
capability, health, cooldown, and budget controls.

Common strategies:

- `local_first`: local lane, then permitted remote fallbacks
- `free_first`: curated OpenRouter free lane first
- `paid_first`: paid lanes first
- `best_available`: policy-ranked candidate chain
- `strict_provider`: no cross-provider fallback

Use Router route-test before a real request when diagnosing selection. Provider
and budget views show allowlists, decision evidence, rate limits, spend, and
governance history.

## Evaluation

Evaluation suites contain prompts/cases, candidate variants, thresholds, and
optional judge configuration. Runs preserve raw output, latency, usage/cost,
deterministic scores, judge evidence, reports, and compact comparison artifacts.
Use async runs for larger suites. See [Evaluation](../EVALUATION.md).

## Companion applications

- **SillyTavern:** chat UI pointed at LLM Manager's OpenAI-compatible route or a
  specific local slot.
- **TGW WebUI/API:** independent one-off testing lane. This host intentionally
  permits unauthenticated public binding; clean-host defaults are loopback.
- **OpenClaw:** agent gateway with token/device pairing and WebSocket proxying.

Their controls appear only when the component is installed. A configured systemd
unit is required before start/stop/restart/log buttons are active.

## Troubleshooting quick map

- Dashboard stays Loading: `/ready`, reverse proxy path, browser network panel,
  API journal.
- Empty model dropdown: Setup backend state, model inspection capability, model
  folder location, then `POST /components/refresh`.
- Switch rollback: engine journal and exact-model readiness response.
- Install/download failed: Setup job log; fix prerequisite/disk/config and Retry.
- Resource request 503: manager is OFF by design; do not enable it merely to clear
  an error unless automation is intended.
- App card absent: component is not installed; use Setup.
