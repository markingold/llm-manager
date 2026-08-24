# SillyTavern

SillyTavern is an optional chat frontend. It does not own models and is not a
backend selection. Point it at LLM Manager's routed OpenAI-compatible surface or a
specific local slot according to the project policy.

## Detection and install

The component ID is `sillytavern`. Setup detects
`/srv/2bananas/engines/SillyTavern/server.js` and the loaded systemd unit. A managed
install checks out the pinned revision and installs its lockfile dependencies,
then stops in `installed_unconfigured` state until an operator activates the unit.

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now llm-sillytavern.service
```

## Controls

```bash
curl -sS http://127.0.0.1:8101/engines/sillytavern/status
curl -sS -X POST http://127.0.0.1:8101/engines/sillytavern/start
curl -sS -X POST http://127.0.0.1:8101/engines/sillytavern/stop
curl -sS http://127.0.0.1:8101/engines/sillytavern/logs
```

The Operations card exists only when the app is installed. Lifecycle buttons need
a loaded unit. Configure `SILLYTAVERN_PORT`, `SILLYTAVERN_BIND_HOST`,
`SILLYTAVERN_PUBLIC_URL`, and `SYSTEMD_SILLYTAVERN` in the service environment.

## Safety

The packaged default binds to loopback. Review SillyTavern's own user access,
extension, and API key settings before external exposure. Chat content is not read
by LLM Manager unless it passes through a routed inference/evaluation endpoint;
operational diagnosis should use status codes and error logs without collecting
conversation bodies.
