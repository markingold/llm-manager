# OpenClaw

OpenClaw is also an allowlisted optional component in the Setup catalog. On a
clean host, a managed install checks out the pinned commit and builds its locked
dependencies, but does not configure credentials, create a gateway identity, or
enable the systemd unit. Those remain explicit operator steps. The deployment
details below describe the current 2bananas host and intentionally differ from
the generic packaged service account/state path.

OpenClaw is installed as a pinned stable source checkout at
`/srv/2bananas/engines/openclaw`. Its writable state, gateway configuration,
workspace, credentials, and sessions live separately in
`/srv/2bananas/engines/openclaw-data`.

The host uses Node.js 24.15.0 from `/home/nova/.nvm`. The service runs the
built checkout with `llm-openclaw.service`, listens only on
`127.0.0.1:18789`, and serves its Control UI below `/openclaw`. Apache
terminates TLS and proxies `https://lab.2bananas.fun/openclaw/` to that
loopback listener, including WebSocket upgrades.

The reusable Apache vhost fragments are tracked in
`deploy/apache/openclaw-lab-ssl.conf` and
`deploy/apache/openclaw-lab-http.conf`.

## Security baseline

- Gateway authentication uses a randomly generated token stored only in the
  mode-0600 OpenClaw configuration.
- The browser origin allowlist contains only `https://lab.2bananas.fun`.
- The gateway trusts forwarded-client metadata only from the loopback Apache
  proxy.
- The initial tool profile is `messaging`; host command execution is denied and
  elevated tools are disabled until an operator deliberately changes them.
- The systemd unit runs as `nova`, uses a private temporary directory, prevents
  privilege escalation, and grants write access only to `openclaw-data`.

Do not add provider credentials to this repository or to the systemd unit.
Use OpenClaw's auth flow or its protected state directory.

## Service control

The LLM Manager Operations page exposes Start, Stop, Restart, Tail logs, and
Open OpenClaw controls. The equivalent API endpoints are:

```text
GET  /engines/openclaw/status
POST /engines/openclaw/start
POST /engines/openclaw/stop
POST /engines/openclaw/restart
GET  /engines/openclaw/logs?lines=160
```

Direct operator commands:

```bash
sudo systemctl status llm-openclaw
sudo systemctl start llm-openclaw
sudo systemctl stop llm-openclaw
sudo journalctl -u llm-openclaw -n 100 --no-pager
```

## First browser login

Open `https://lab.2bananas.fun/openclaw/`. The Control UI asks for the gateway
token. Retrieve it locally without copying it into project files:

```bash
jq -r '.gateway.auth.token' \
  /srv/2bananas/engines/openclaw-data/openclaw.json
```

OpenClaw's `config get gateway.auth.token` command intentionally prints
`__OPENCLAW_REDACTED__`; use the protected local configuration command above
when an operator needs the actual value for the Control UI.

Treat that value like a password. Rotate it with `openclaw doctor
--generate-gateway-token`, then restart `llm-openclaw`.

In this deployment the token is required even though the generic Control UI
labels it optional: the gateway deliberately uses `gateway.auth.mode: token`.
Use `wss://lab.2bananas.fun/openclaw/` as the WebSocket URL. Apache also accepts
the slashless WebSocket URL for compatibility, but the trailing-slash form is
canonical. A `token_missing` gateway log entry means transport is working and
the browser must be given the token; do not disable authentication to avoid
that step.

The first HTTPS browser may also request device approval after token entry. In
that case, leave the browser open, inspect the pending request, and approve its
current request ID:

```bash
export OPENCLAW_STATE_DIR=/srv/2bananas/engines/openclaw-data
export OPENCLAW_CONFIG_PATH=/srv/2bananas/engines/openclaw-data/openclaw.json
/home/nova/.nvm/versions/node/v24.15.0/bin/node \
  /srv/2bananas/engines/openclaw/openclaw.mjs devices list
/home/nova/.nvm/versions/node/v24.15.0/bin/node \
  /srv/2bananas/engines/openclaw/openclaw.mjs devices approve <requestId>
```

For connection troubleshooting, check the two layers independently:

```bash
sudo systemctl is-active llm-openclaw
sudo journalctl -u llm-openclaw -n 100 --no-pager
sudo tail -n 100 /var/log/apache2/lab.2bananas.fun-ssl_access.log
```

An Apache `101` response confirms that the WebSocket upgrade reached the
gateway. An OpenClaw `token_missing` or `token_mismatch` entry is then an
authentication problem, not a proxy or service outage.

## Model provider configuration

OpenClaw currently has a default `openai/gpt-5.5` route configured through the
host's existing Codex app-server integration. No OpenAI API key was copied into
OpenClaw. That synthetic route requires local execution and is blocked by the
hardened `tools.exec.mode: deny` policy; do not enable general execution merely
to make the model route work. The planned production path is the first-class
LLM Manager provider described in `openclaw_integration.md`. For temporary
independent provider testing and predictable API billing, configure one through
the Control UI or run an onboarding flow with the same state variables used
above. OpenRouter is the most natural first hosted provider on this host:

```bash
export OPENCLAW_STATE_DIR=/srv/2bananas/engines/openclaw-data
export OPENCLAW_CONFIG_PATH=/srv/2bananas/engines/openclaw-data/openclaw.json
/home/nova/.nvm/versions/node/v24.15.0/bin/node \
  /srv/2bananas/engines/openclaw/openclaw.mjs onboard \
  --auth-choice openrouter-oauth
```

The OAuth flow stores its credential in OpenClaw's protected auth profile.
After onboarding, select a model in the Control UI or with:

```bash
/home/nova/.nvm/versions/node/v24.15.0/bin/node \
  /srv/2bananas/engines/openclaw/openclaw.mjs models set \
  openrouter/<provider>/<model>
```

OpenClaw can also use a local OpenAI-compatible endpoint. The current LLM
Manager router does not expose an OpenAI-compatible `/v1/chat/completions`
gateway, so configuring `http://127.0.0.1:8500/v1` would connect directly to
the chat slot and bypass LLM Manager routing. A manager compatibility gateway
should be added before treating dynamic local model switching as transparent
to OpenClaw.

## Updating

The checkout is pinned to stable tag `v2026.7.1-2`. Review release notes before
moving the tag, then rebuild with the locked package manager and restart:

```bash
cd /srv/2bananas/engines/openclaw
source /home/nova/.nvm/nvm.sh
nvm use 24.15.0
corepack pnpm install --frozen-lockfile
corepack pnpm build
sudo systemctl restart llm-openclaw
```
