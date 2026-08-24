# Engine and model filesystem runbook

## Canonical roots

- control-plane source: `/srv/2bananas/projects/llm-manager`
- engine/tool/app installs: `/srv/2bananas/engines`
- model folders: `/srv/2bananas/engines/models`
- packaged state: `/var/lib/llm-manager`
- packaged config: `/etc/llm-manager`

Host-specific units may set `SERVER_MODELS_DIR` to TGW's runtime-facing
`user_data/models`. In that layout the actual model directories remain under the
canonical models root and runtime aliases/links must resolve there.

## Layout

```text
/srv/2bananas/engines/
  models/
    <one-folder-per-model>/
    chat_active_model -> <model>
    intent_active_model -> <model>
    small_active_model -> <model>
    embed_active_model -> <model>
  .llm-manager-staging/          incomplete managed component work
  .llm-manager-components/       immutable managed component versions
  llama.cpp-src -> .llm-manager-components/...
  vllm-env -> .llm-manager-components/...
  text-generation-webui -> .llm-manager-components/...
  tabbyapi-src -> .llm-manager-components/...
  SillyTavern -> .llm-manager-components/...
  openclaw -> .llm-manager-components/...
  exllamav2 -> .llm-manager-components/...
  exllamav3 -> .llm-manager-components/...
```

Existing operator-owned directories do not need conversion to managed symlinks.
The catalog detects them and the installer refuses to overwrite them.

## Ownership

Engine/model roots must be writable by the service account only where the Setup
installer/downloader is authorized. Prefer an operator group and setgid directory;
never use world-writable permissions. Secrets and logs/state use separate private
directories.

## Migration

1. Turn the resource manager OFF.
2. Inventory services, port owners, GPU processes, source directories, model
   folders, and active symlink targets.
3. Stop only the lane being migrated.
4. Copy model data with metadata preserved; compare size/file counts or hashes.
5. Use `/models/load` to create/switch the canonical alias instead of editing a
   live link by hand.
6. Start and verify the exact model readiness before migrating another lane.
7. Keep the old source until acceptance and backup are complete.

Read-only preflight:

```bash
curl -sS http://127.0.0.1:8101/resources/control
curl -sS http://127.0.0.1:8101/components
curl -sS http://127.0.0.1:8101/models
curl -sS http://127.0.0.1:8101/engines/status
nvidia-smi
find /srv/2bananas/engines/models -maxdepth 1 -mindepth 1 -printf '%f -> %l\n'
```

Unit wiring:

```bash
systemctl cat llm-manager-api.service | rg 'LLM_MANAGER|SERVER_MODELS|SYSTEMD_'
systemctl cat llm-a.service llm-b.service llm-c.service llm-embed.service | rg 'ExecStart|WorkingDirectory|EnvironmentFile'
```

## Managed staging recovery

`GET /component-jobs` is authoritative. After an API restart, unfinished jobs are
`interrupted` and can be reviewed/retried. Do not delete a staging directory while
a queued/running/cancelling record exists. Version directories without stable
links are not active and may be reviewed manually.

## Verification checklist

- [ ] `llm-manager-deploy doctor` passes
- [ ] component registry and detected roots match the intended host
- [ ] each active alias resolves within the configured models root
- [ ] only installed/available programs appear in Operations/backend choices
- [ ] slot backend and model format/capability agree
- [ ] exact model readiness succeeds after sequential start
- [ ] Setup job paths and state/log directories have restrictive ownership
- [ ] no duplicate unmanaged weight store remains after backup/acceptance

Related: [Installation](INSTALLATION.md), [CLI guide](../CLI_GUIDE.md),
[Model hosting](../MODEL_HOSTING.md), and [Security](../SECURITY.md).
