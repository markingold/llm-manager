# LLM Manager

LLM Manager is a local AI control plane for model hosting, provider routing,
evaluation, and optional machine-wide GPU/RAM scheduling. It is designed around
multiple systemd-managed inference slots but also coordinates image and video
runtimes owned by Creative Studio.

The current local backends are llama.cpp, vLLM, TextGen WebUI (TGW), and a pinned
experimental TabbyAPI lane. Remote routing supports curated OpenRouter free/paid
models and explicitly allowed OpenAI models. Optional companion services include
SillyTavern, standalone TGW WebUI/API, and OpenClaw.

## Safety defaults

- The resource/model manager is persistently **OFF by default**. While it is off,
  telemetry and discovery remain read-only; admissions, drains, unloads,
  restorations, and scheduler ticks fail closed. Use the Resources dashboard
  toggle or `PUT /resources/control` to enable it after reviewing the impact.
- Components are detected from `config/component_registry.json`. Unavailable
  backends and uninstalled companion apps are not offered by operational UI.
- Managed installers are allowlisted and revision-pinned. They stage on the
  destination filesystem and never overwrite an existing install.
- Model downloads require an immutable Hugging Face commit hash and create one
  model directory per download.
- Secrets belong in the configured secrets directory or shared global env file.
  They are not returned by the API or stored in managed-job records.
- The API has no application authentication. Bind it to loopback and expose it
  only through a trusted reverse proxy/network boundary. This host intentionally
  leaves its standalone TGW service unauthenticated; that is a deployment choice,
  not a safe default.

## Architecture

```text
Dashboard / client projects
             |
       FastAPI :8101
       /      |       \
 local slots  providers  evaluation
       |                  |
 component registry   SQLite state
       |
 llama.cpp / vLLM / TGW / TabbyAPI

Optional resource broker (persisted OFF/ON switch)
       |
 dual-GPU placement, leases, profiles, drain/restore
       |
 local LLMs + Creative Studio image/video runtimes
```

The standard slots are `chat` (`:8500`), `intent` (`:8501`), `small`
(`:8502`), and `embed` (`:8503`). A slot can be empty; no model is loaded merely
because the API starts.

## Quick start from a clean host

Requirements: Linux/WSL2, Python 3.10+, Git, and—when applicable—Node 22+,
CMake, NVIDIA drivers, and enough disk space for engines/models.

```bash
git clone https://github.com/markingold/llm-manager.git
cd llm-manager
python3 -m venv venv
venv/bin/pip install -r requirements/api.lock
venv/bin/pip install -e .

venv/bin/llm-manager-deploy doctor \
  --asset-root . \
  --engines-root /srv/2bananas/engines
```

For a host installation, create the `llm-manager` service account and directories,
then run bootstrap with sufficient privileges:

```bash
sudo venv/bin/llm-manager-deploy bootstrap \
  --asset-root . \
  --home /var/lib/llm-manager \
  --config-dir /etc/llm-manager \
  --web-dir /usr/share/llm-manager/web \
  --systemd-dir /etc/systemd/system \
  --sudoers-dir /etc/sudoers.d \
  --run-dir /usr/share/llm-manager/run \
  --service-user llm-manager

sudo cp /etc/llm-manager/llm-manager.env.example /etc/llm-manager/llm-manager.env
sudoedit /etc/llm-manager/llm-manager.env
sudo systemctl daemon-reload
sudo systemctl enable --now llm-manager-api.service
```

Bootstrap is non-destructive: existing files are reported and skipped. Optional
component units are copied but not enabled. The dashboard Setup tab detects the
host and can install catalog-pinned user-space components. System service
activation remains an explicit operator step.

For a source checkout, `venv/bin/llm-manager-api` starts the API directly. The
packaged service binds to loopback by default.

## Dashboard

The static dashboard is under `web/` and expects the API at
`/llm-manager-api`. Its primary views are:

- **Operations:** installed engine slots and companion controls.
- **Resources:** GPU/RAM topology, short GPU history, requests, allocations,
  profiles, events, and the persistent manager OFF/ON control.
- **Router:** route tests, traces, health, queue, and fallback evidence.
- **Evaluation:** suites, runs, reports, sufficiency, and worker/schedule state.
- **Providers/Budget:** curated catalogs, policies, usage, spend, and governance.
- **Jobs:** training and EXL2/EXL3 conversion workflows.
- **Setup:** prerequisite/component detection, pinned installs, pinned model
  downloads, logs, cancellation, and retry.

## Component and model setup

`config/component_registry.json` is the single versioned catalog for component
availability, supported tasks/formats, launchers, readiness contracts, served
model identities, install sources, and immutable revisions. The setup API is:

```text
GET  /components
POST /components/refresh
POST /components/{id}/install
GET  /component-jobs
POST /component-jobs/{id}/cancel
POST /component-jobs/{id}/retry
POST /models/downloads
```

The installer does not install drivers or OS packages, does not update or remove
existing software, and does not enable system services. Those boundaries keep an
unauthenticated local control plane from becoming a general command runner.

## Resource manager

The resource broker manages durable requests, profiles, allocations, leases,
runtime discovery, and lifecycle coordination. Its database switch is
authoritative across restarts. Enabling it starts the scheduler only after a
grace period; disabling it stops new automation without unloading anything that
is already running.

See [Resource Manager Guide](docs/guides/RESOURCE_MANAGER.md) before enabling it,
especially when another project is actively using a GPU.

## Development and validation

```bash
PYTHONPATH=. venv/bin/pytest -q
venv/bin/ruff check llm_manager tests
node --test tests/js/ui-core.test.mjs
venv/bin/python -m build
venv/bin/llm-manager-deploy doctor --asset-root .
```

The test command enforces branch coverage and a minimum aggregate threshold.
CI runs tests, lint, secret scanning, wheel/sdist builds, packaged-asset checks,
and clean-host bootstrap validation.

## Documentation

- [Documentation index](docs/INDEX.md)
- [Installation guide](docs/guides/INSTALLATION.md)
- [User guide](docs/guides/USER_GUIDE.md)
- [CLI/operator guide](docs/CLI_GUIDE.md)
- [HTTP API](docs/API.md)
- [Model hosting](docs/MODEL_HOSTING.md)
- [Resource manager](docs/guides/RESOURCE_MANAGER.md)
- [External integration](docs/guides/EXTERNAL_INTEGRATION.md)
- [Security](docs/SECURITY.md)
- [Evaluation](docs/EVALUATION.md)
- [Current roadmap](docs/plans/ROADMAP.md)

Historical reports and retired plans are evidence for their dates; they are not
current runtime authority.
