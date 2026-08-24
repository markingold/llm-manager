# Installation guide

This guide covers a clean Linux or WSL2 host. Existing 2bananas deployments can
use the same validation commands without replacing their host-specific units.

## 1. Host prerequisites

Required for the control plane:

- Python 3.10 or newer
- Git
- a dedicated service account and writable state directory
- a trusted reverse proxy or private network boundary

Required only for matching components:

- NVIDIA driver and `nvidia-smi` for GPU scheduling/telemetry
- CMake and a CUDA development toolchain to build llama.cpp with CUDA
- Node.js 22+, npm, and Corepack for SillyTavern/OpenClaw
- Python's `venv` module for isolated Python components
- enough local disk for pinned source trees, Python/Node dependencies, and models

LLM Manager deliberately does not install drivers or OS packages.

## 2. Install the Python package

```bash
git clone https://github.com/markingold/llm-manager.git
cd llm-manager
python3 -m venv venv
venv/bin/pip install -r requirements/api.lock
venv/bin/pip install -e .
```

Use `requirements/dev.lock` for a development checkout. Training dependencies are
separate in `requirements/training.lock`.

## 3. Validate before writing host files

```bash
venv/bin/llm-manager-deploy doctor \
  --asset-root . \
  --engines-root /srv/2bananas/engines
```

Doctor validates required static/config/systemd assets, configuration schemas,
the component registry, SQLite migrations, systemd supervision directives, and
host prerequisite detection. Optional missing engines are reported as unavailable
and do not make doctor fail.

## 4. Prepare host ownership

Example commands (adjust paths and group policy for your host):

```bash
sudo useradd --system --home /var/lib/llm-manager --shell /usr/sbin/nologin llm-manager
sudo install -d -o llm-manager -g llm-manager -m 0750 /var/lib/llm-manager
sudo install -d -o llm-manager -g llm-manager -m 0750 /srv/2bananas/engines
sudo install -d -o llm-manager -g llm-manager -m 0750 /srv/2bananas/engines/models
```

If human operators need to manage the engine tree, use a shared group and setgid
directories instead of making them world-writable.

## 5. Bootstrap packaged assets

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
```

Bootstrap creates private state/secrets directories and copies missing files. It
never replaces an existing file. Re-running it is safe, but upgrades must be
reviewed and merged explicitly when an operator-owned file already exists.

Copied optional units:

- `llm-tgw-webui.service`
- `llm-sillytavern.service`
- `llm-openclaw.service`

They are not enabled or started by bootstrap.

## 6. Configure

```bash
sudo cp /etc/llm-manager/llm-manager.env.example /etc/llm-manager/llm-manager.env
sudo chmod 0640 /etc/llm-manager/llm-manager.env
sudoedit /etc/llm-manager/llm-manager.env
```

Important settings:

- `LLM_MANAGER_ENGINES_ROOT`
- `SERVER_MODELS_DIR`
- per-slot API bases and systemd unit names
- provider allowlists/policies in `/etc/llm-manager`
- `OPENROUTER_API_KEY`, `OPENAI_API_KEY`, and `HF_TOKEN` only in a protected env
  file, never in JSON catalogs or command lines

The project also supports a shared global env file. See [Security](../SECURITY.md)
for precedence and permissions.

## 7. Start only the API

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now llm-manager-api.service
curl -fsS http://127.0.0.1:8101/ready
```

Starting the API does not load a model. The resource manager remains OFF until
explicitly enabled through its persisted control endpoint.

## 8. Install optional engines and apps

Open the dashboard Setup tab or query `GET /components`. An installation request
must name an allowlisted component and explicitly acknowledge the unattended
install:

```bash
curl -sS -X POST http://127.0.0.1:8101/components/llamacpp/install \
  -H 'Content-Type: application/json' \
  -d '{"acknowledge_unattended_install":true}'
```

Installs are staged under `.llm-manager-staging`, verified against the immutable
catalog revision, moved into `.llm-manager-components`, and exposed through a
stable symlink. Existing paths are never overwritten. Inspect progress with:

```bash
curl -sS http://127.0.0.1:8101/component-jobs
```

Companion apps normally become `installed_unconfigured` until their service unit,
state directory, and app-specific configuration are ready. Then run
`systemctl daemon-reload` and explicitly enable the desired unit.

## 9. Download models safely

Resolve the model's full Hugging Face commit SHA, then use Setup or:

```bash
curl -sS -X POST http://127.0.0.1:8101/models/downloads \
  -H 'Content-Type: application/json' \
  -d '{
    "repo_id":"owner/model",
    "revision":"0123456789abcdef0123456789abcdef01234567",
    "local_name":"owner-model-revision",
    "include_patterns":["*.safetensors","*.json","tokenizer*"]
  }'
```

The destination must not already exist. The job rejects traversal and escaping
symlinks and promotes the completed folder atomically.

## 10. Reverse proxy and exposure

Keep `:8101` on loopback. Proxy `/llm-manager-api/` and the static dashboard only
inside a trusted network. WebSocket companion apps need their own proxy rules;
OpenClaw's example is documented in [OpenClaw](../openclaw.md).

## 11. Acceptance checks

```bash
curl -fsS http://127.0.0.1:8101/health
curl -fsS http://127.0.0.1:8101/components
curl -fsS http://127.0.0.1:8101/resources/control
curl -fsS http://127.0.0.1:8101/models
```

Expected initial resource state is `manager_enabled: false`. Operational model and
backend choices should contain only detected available software.
