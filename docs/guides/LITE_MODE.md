# Lite mode

Lite mode runs the existing remote-provider router and evaluation features without
managing local inference engines. Set `LLM_MANAGER_MODE=lite` in the service's
environment and restart the process to apply it. The default is `full`; an
invalid value prevents startup. An environment file must be loaded by the
service manager for its settings to reach the process.

Configure remote provider credentials, model catalogs and budgets as usual.
Lite removes local lanes from routing and rejects explicit local requests and
local evaluation candidates; it does not change paid/free restrictions. Local
engine, model and resource-management APIs are unavailable. Existing local
settings and state are not deleted. `/capabilities` reports the active profile.

The evaluation worker still runs, but automatic evaluation scheduling defaults
to off in Lite to avoid unexpected benchmark costs. To enable it deliberately,
set `EVAL_SCHEDULER_AUTOSTART=true` after reviewing the configured schedules,
provider prices and budgets. Manually initiated evaluations can still incur
charges. Readiness checks configured remote capabilities and credentials; it
does not prove a provider is reachable or that a model is currently available.

The dashboard detects the active profile at startup. Lite exposes the router,
evaluations and provider/budget governance; engine and resource controls are
hidden. The mode is changed through the service environment, not the dashboard.

## GCE installation (Linux/systemd)

The Lite branch can be checked out independently of `main`. If the destination
already contains a checkout or installation, inspect its branch, uncommitted
changes, service units and configuration first; do not overwrite them. For a
new checkout, with GitHub access configured:

```sh
git clone --branch feat/lite-mode https://github.com/markingold/llm-manager.git /srv/2bananas/projects/llm-manager
```

The following example uses a dedicated service identity and `/opt/llm-manager`
for the Python environment; the checkout can remain under `/srv/2bananas`.
Install Python 3.10+ with venv support and Git first. Run the administrative
commands on the destination host only after reviewing them:

```sh
sudo useradd --system --home-dir /var/lib/llm-manager --shell /usr/sbin/nologin llm-manager
sudo mkdir -p /opt/llm-manager
sudo python3 -m venv /opt/llm-manager/venv
sudo /opt/llm-manager/venv/bin/pip install -r /srv/2bananas/projects/llm-manager/requirements/api.lock
sudo /opt/llm-manager/venv/bin/pip install --no-deps /srv/2bananas/projects/llm-manager
sudo /opt/llm-manager/venv/bin/llm-manager-deploy doctor --profile lite
sudo /opt/llm-manager/venv/bin/llm-manager-deploy bootstrap --profile lite --service-user llm-manager
```

If the `llm-manager` user already exists, verify its intended ownership and
reuse it rather than running `useradd` again. The bootstrap skips existing
configuration and unit files, so review any pre-existing files before starting
the service. Python dependency lock wheels must be available for the host's
Python version and architecture; the lock was generated on Python 3.10.

Bootstrap preserves existing files. It creates the provider catalogs and Lite
unit, but no engine units, launchers or sudoers rules. Put provider keys in
`/var/lib/llm-manager/secrets/.env`, owned by `llm-manager` with mode `0600`.
For example, add `OPENROUTER_API_KEY=...` using a private editor; don't paste
keys into shell history. Configure `/etc/llm-manager/provider_models.json` and
`provider_policies.json`, including suitable paid/free limits, before routing.
The installed service binds to `127.0.0.1:8101` and its mode and bind address
are enforced by the unit. Non-secret overrides such as the optional scheduler
setting belong in `/etc/llm-manager/llm-manager.env`.

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now llm-manager-lite.service
sudo systemctl status llm-manager-lite.service
curl -fsS http://127.0.0.1:8101/capabilities
```

Serve `/usr/share/llm-manager/web` at `/llm-manager/` and reverse-proxy
`/llm-manager-api/` to `http://127.0.0.1:8101/` through your existing web
gateway. The API has administrative and spend-capable endpoints and Lite does
not add authentication: **do not expose it or the dashboard publicly without
an authenticated gateway and appropriate network controls**. Restrict GCE
firewall rules too. Account-level provider spending controls are advisable;
separate installations do not share a global budget.

For an upgrade, update the checkout and reinstall into the same virtualenv.
Bootstrap intentionally skips existing web files, so deploy the updated static
assets with your normal versioned/atomic web deployment process after backing
up or preserving any local customization. Restart the service after upgrading.
No real GCE host has been validated by this change; see the
[three-phase plan](../plans/LITE_MODE_PLAN.md). Evaluation-result sharing is
not implemented yet.
