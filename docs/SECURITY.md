# Security

## Trust boundary

LLM Manager currently has no application authentication. Treat every HTTP write
endpoint as privileged. Bind the API and local engines to loopback where possible,
then expose only required routes through an authenticated reverse proxy, VPN, or
trusted LAN. CORS permissiveness is not an access-control mechanism.

The current 2bananas host intentionally keeps standalone TGW bound publicly with
no authentication. Document that exception in the host firewall/proxy policy and
do not copy it as a clean-host default.

## Secrets

- Store secrets in `/var/lib/llm-manager/secrets/.env`, a project-local protected
  env file, or the configured shared global env file.
- Directory mode should be `0700`; secret files should be `0600` or `0640` with a
  restricted service group.
- Never place tokens in `provider_models.json`, `component_registry.json`, unit
  command lines, dashboard fields, model folders, or Git.
- API knob reads are redacted. Managed job payloads never contain credentials.
- Managed log files are mode `0600`; API log tails redact known token formats and
  current secret environment values.
- Run `scripts/check_secrets.py` and inspect staged changes before every push.

## Filesystem boundaries

Model, source, conversion, adapter, and install paths are resolved against
explicit roots. Traversal, unsafe child names, escaping symlinks, and arbitrary
absolute paths are rejected. Managed installers/downloaders stage and atomically
promote results without overwriting an existing target.

The Setup installer is not a general shell interface. Components, repositories,
commands, package versions, install directories, and Git revisions come only from
the validated catalog. OS packages, drivers, update, uninstall, service enable,
and arbitrary URLs remain manual operator actions.

## Process control

Job cancellation signals only a live `Popen` object owned by the current API
process and its process group. Persisted PIDs are never signalled. After restart,
unfinished managed jobs become `interrupted` and require explicit retry.

Engine service control is allowlisted through configured systemd units and the
sudoers policy. Review generated units before installation and keep the sudo rule
narrow.

## Browser safety

Dashboard data from models, providers, evaluations, logs, and jobs is untrusted.
Rendering code uses text nodes or escaping helpers; no endpoint response should be
inserted as raw HTML. Regression tests cover stored markup payloads.

## Provider and evaluation data

Prompts and outputs may be sensitive even when API keys are safe. Remote provider
routing sends prompt content off-host. Projects must opt into paid/remote lanes
according to their data policy. Evaluation artifacts and SQLite state should be
backed up and permissioned as application data.

## OpenClaw

OpenClaw uses its own gateway token and one-time browser device pairing. Keep its
gateway on loopback behind a WebSocket-capable HTTPS proxy. Do not expose its
state/config directory through the dashboard or static server.
