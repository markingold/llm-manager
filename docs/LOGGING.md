# Logging

The API emits structured JSON to stdout/stderr for journald or a container log
collector. Configure `LOG_LEVEL` and `LOG_FORMAT` in the service environment.
Request records include request ID, method, path, status, and duration; lifecycle,
resource, governance, router, and recovery paths add stable event/reason fields.

```bash
journalctl -u llm-manager-api.service -n 200 --no-pager
journalctl -u llm-manager-api.service -f
journalctl -u llm-manager-engine@chat.service -n 200 --no-pager
```

Managed component/model jobs write private files under
`$LLM_MANAGER_LOG_DIR/managed-jobs`. Paths are stored in SQLite; files are mode
`0600`. `GET /component-jobs/{id}?include_log=true` returns only a bounded tail and
redacts known token formats plus configured secret values.

Training/conversion jobs use the main job log directory and preserve their log
path in durable metadata. Provider decision records and resource events are stored
in SQLite/configured runtime state, not inferred from process logs.

Never log request authorization headers, provider/Hugging Face tokens, OpenClaw
gateway credentials, or full secret environment dumps. Prompt and output text may
also be sensitive; preserve it only in evaluation artifacts that require it and
restrict state/database backups accordingly.
