# Project-checkout host units

These files are the source for the legacy-named units installed on the current
2bananas host. They intentionally preserve the established names consumed by
the API and other operator tooling.

Install mapping:

- `llm-a.service` -> `/etc/systemd/system/llm-a.service`
- `llm-a-gpu1.service` -> `/etc/systemd/system/llm-a-gpu1.service`
- `llm-b.service` -> `/etc/systemd/system/llm-b.service`
- `llm-c.service` -> `/etc/systemd/system/llm-c.service`
- `llm-tgw-webui.service` -> `/etc/systemd/system/llm-tgw-webui.service`
- `llm-sillytavern.service` -> `/etc/systemd/system/llm-sillytavern.service`
- `llm-openclaw.service` -> `/etc/systemd/system/llm-openclaw.service`
- `llm-manager-api.service.d/openclaw.conf` -> `/etc/systemd/system/llm-manager-api.service.d/openclaw.conf`
- each `*.service.d/resources.conf` -> the matching systemd drop-in

`llm-embed.service` and `llm-manager-api.project.service` live one directory up.

Local model engines are currently on-demand, including chat and embeddings. Keep
`llm-a.service`, `llm-a-gpu1.service`, `llm-b.service`, `llm-c.service`,
`llm-embed.service`, `llm-dual.service`, and `llm-tgw-webui.service` disabled for
boot; start them manually or through a workload request. The resource registry and
persisted runtime desired states must remain `on-demand` so Model Manager does not
restore idle models automatically at launch. Disabling boot startup does not stop
an engine that is already running. The API and companion apps may still start at
boot.

Engine configuration errors exit with status 78. The units do not restart that
status. Other failures retain bounded restart recovery through `Restart=on-failure`,
backoff, and systemd start limits.

The chat and Creative Studio runtime units use stable NVIDIA UUIDs. Do not
replace them with CUDA ordinal numbers: ordinals can change after a card is
lost, recovered, or the host reboots.
