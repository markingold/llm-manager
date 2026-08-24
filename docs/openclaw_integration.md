# OpenClaw integration plan

Status: proposed architecture; implementation requires separate approval  
Last reviewed: 2026-08-18

## Purpose

OpenClaw should become the conversational orchestration layer for the
2bananas ecosystem. It should help a person discover capabilities, coordinate
multi-step work, schedule recurring work, and report results. It should not
replace the services that already own models, GPU scheduling, operational
health, messaging, or domain data.

The central design rule is:

> OpenClaw decides what capability to invoke; the owning service decides how
> that capability is safely executed.

This keeps one source of truth for each concern and avoids creating a second
GPU scheduler, Discord bot, system monitor, or personal-data store inside
OpenClaw.

## Proposed architecture

```text
Web Control UI       Dispatch/Discord       Smart Assistant voice
       \                    |                       /
        +---------------- OpenClaw ----------------+
                           |
                  typed capability layer
                           |
       +-------------------+--------------------+
       |                   |                    |
  LLM Manager        Banana Monitor        domain APIs
  models/GPU/evals   health/logs/actions   Creative Studio,
                                          Life OS, HA, etc.
       |                   |                    |
       +---------------- Dispatch -------------+
                    delivery and notifications
```

OpenClaw owns conversations, agents, TaskFlows, and automation intent. Calls
across the boundary should use narrow, typed tools with explicit schemas,
timeouts, idempotency keys, and auditable results. OpenClaw should not receive
general shell access merely to integrate another project.

## Current baseline

The installed OpenClaw instance currently has these deliberate constraints:

- Checkout: `/srv/2bananas/engines/openclaw`
- State: `/srv/2bananas/engines/openclaw-data`
- Service: `llm-openclaw.service`
- Gateway: `127.0.0.1:18789`, reverse-proxied at
  `https://lab.2bananas.fun/openclaw/`
- Authentication: gateway token
- Tool profile: `messaging`
- Shell execution: denied
- Elevated execution: disabled
- Channels, hooks, MCP servers, and media models: not yet configured
- Cron support: available

LLM Manager can start and stop the OpenClaw service, but OpenClaw inference is
not yet routed through LLM Manager. The current default model route is a
synthetic Codex app-server route using `openai/gpt-5.5`. In the hardened
deployment, attempts currently fail because that route requires local execution
while `tools.exec.mode` is deliberately denied. Do not weaken the tool policy
to accommodate it. Replace the route with the proposed LLM Manager provider,
which will also bring provider selection, budgets, availability checks, and
local GPU arbitration under the correct owner.

## Ownership boundaries

| Concern | Authoritative owner | OpenClaw's role |
| --- | --- | --- |
| Conversations, agents, TaskFlows, automations | OpenClaw | Own and coordinate |
| Model/provider selection, budgets, fallbacks | LLM Manager | Request a policy alias |
| GPU/VRAM scheduling and model lifecycle | LLM Manager | Submit workload requirements |
| Image/video generation and artifacts | Creative Studio | Guide and monitor jobs |
| Health, logs, incidents, safe service actions | Banana Monitor | Explain and request actions |
| Messaging and notifications | Dispatch | Compose and request delivery |
| Personal facts and routines | Life OS | Converse over its API |
| Curated notes | Knowledge Cards | Search, summarize, and link |
| Source-code knowledge | Code Indexer | Query exported/indexed evidence |
| Voice capture/playback | Smart Assistant | Provide the dialogue/orchestration layer |

These boundaries are important even when OpenClaw could technically implement
a feature itself. For example, its bundled Comfy support should not become a
parallel Creative Studio job system, and its Discord support should not become
a second public bot beside Dispatch.

## Prioritized integration work

### 1. Make LLM Manager a first-class OpenClaw provider

This is the highest-value prerequisite. Add one OpenAI-compatible OpenClaw
provider that targets LLM Manager, then expose stable policy aliases rather
than backend-specific model names:

- `auto`: choose from capability, privacy, availability, and budget
- `local`: require a local model
- `low`: inexpensive routine work
- `medium`: stronger paid or local work with moderate cost
- `high`: frontier-quality work
- `private`: prohibit external providers

OpenClaw should select an alias or state a capability requirement. LLM Manager
should own the concrete checkpoint/provider, free and paid fallbacks, budget
enforcement, queueing, and GPU placement. There must be one canonical manager
route so that OpenClaw cannot accidentally bypass those controls through a
second provider definition.

Acceptance criteria:

- Chat completion requests travel through LLM Manager.
- The selected route and fallback are visible in both systems' audit data.
- Local-only and paid-budget policies fail closed.
- Provider outages exercise LLM Manager's fallback chain.
- Streaming, cancellation, timeouts, and usage accounting work end to end.

### 2. Add a read-only operations capability pack

Give OpenClaw typed tools for questions such as:

- What projects and services exist?
- Which services are healthy or degraded?
- Which models are loaded, queued, or idle?
- How much VRAM and RAM are in use?
- What recent failures occurred for a named service?
- What jobs are running in Creative Studio or LLM Manager?

The tools should query the project/service registry, Banana Monitor, LLM
Manager, and relevant domain APIs. They should return bounded structured data,
not unrestricted log files or arbitrary filesystem content. This provides
immediate practical value without granting mutation authority.

### 3. Use Dispatch as OpenClaw's messaging boundary

Do not run a second ecosystem Discord bot inside OpenClaw. Add a Dispatch
adapter that can:

1. acknowledge an incoming request,
2. hand it to an OpenClaw session or automation,
3. receive the asynchronous result, and
4. deliver it through Dispatch.

The bridge should include correlation IDs, idempotency keys, message-size
limits, retries, and a clear distinction between user-visible replies and
operator-only diagnostics. OpenClaw should receive only the narrow Dispatch
capabilities it needs, never the general Dispatch gateway bearer credential.

### 4. Build a daily ecosystem briefing

A scheduled OpenClaw automation can aggregate:

- unhealthy or flapping services,
- failed or long-running jobs,
- GPU pressure and stale loaded models,
- recent project activity,
- due Life OS items,
- selected Home Assistant alerts, and
- model evaluation or provider availability changes.

It should generate a concise briefing and ask Dispatch to deliver it. Alerts
that require immediate action should remain event-driven; the briefing is a
summary, not an incident detector.

### 5. Add a Creative Studio concierge

OpenClaw can turn conversational requests into Creative Studio job drafts,
explain expected resource use, submit approved jobs, and report progress. The
actual generation lifecycle must remain in Creative Studio, while LLM Manager
continues to arbitrate VRAM, model loading, and preemption.

A safe flow is:

```text
request -> structured draft -> cost/resource preview -> confirmation
        -> Creative Studio job -> LLM Manager lease -> artifact -> Dispatch
```

OpenClaw must not invoke an independently configured Comfy workflow when the
same work belongs to Creative Studio. Doing so would bypass queueing, artifact
tracking, and resource policy.

### 6. Make Life OS conversational without moving its data

Life OS should remain authoritative for routines, plans, preferences, and
personal facts. OpenClaw can provide a conversational layer that searches,
summarizes, proposes changes, and invokes explicit Life OS commands after
confirmation. Sensitive content should default to the `private` model policy.

### 7. Connect Smart Assistant as a voice edge

Smart Assistant should handle capture, speech-to-text, playback, and local
wake/transport concerns. OpenClaw should handle longer dialogue and
cross-service orchestration. Local fallback behavior should continue to work
when OpenClaw or the network is unavailable.

### 8. Integrate Home Assistant through its official MCP server

Use Home Assistant's official MCP endpoint (`/api/mcp`) rather than adding
bespoke entity-control logic to OpenClaw. Start with entity discovery and
read-only state queries. Add write actions later with an allowlist and explicit
confirmation for locks, alarms, doors, climate changes, and destructive or
privacy-sensitive operations.

### 9. Add Knowledge Cards and Code Indexer as evidence sources

OpenClaw can act as a librarian across curated notes and source-code evidence.
Responses should include links or source identifiers so a user can inspect the
underlying evidence. Because the Code Indexer API is intentionally disabled in
the current deployment, begin with its supported export or CLI boundary and
only add a read-only API after its authorization and exposure model is defined.

### 10. Feed real workload evidence into LLM Manager evaluations

With user consent, capture sanitized task templates, selected model aliases,
latency, failures, cost, and explicit quality feedback. LLM Manager can turn
that evidence into regression suites and routing decisions. Do not use private
conversation transcripts as an evaluation corpus by default.

### 11. Add mutations only after the read path is dependable

Later capability packs may restart a failed service, cancel a job, submit a
generation, or update a Life OS item. Each mutation needs:

- a fixed operation and constrained target,
- authorization independent of prompt text,
- a preview of the effect,
- confirmation proportional to impact,
- idempotency and timeout behavior,
- an audit record, and
- a truthful result from the owning service.

Arbitrary shell execution is not a substitute for these controls.

## Security model

Keep these defaults throughout the rollout:

- Keep `tools.exec` denied and elevated tools disabled.
- Keep the gateway on loopback behind the existing TLS reverse proxy.
- Keep gateway token authentication enabled; never place the token in tracked
  configuration, documentation, URLs committed to source control, or logs.
- Prefer fixed-schema tools over shell, broad filesystem access, or generic
  HTTP proxy tools.
- Give each adapter a distinct, least-privilege credential.
- Treat browser sessions, conversation transcripts, tool arguments, and model
  traces as sensitive operational data.
- Require a private/local model lane for tasks containing protected personal
  data unless the user explicitly approves an external provider.
- Require confirmation for consequential external messages and state changes.
- Record caller, tool, target, policy decision, correlation ID, and outcome.
- Apply rate limits, bounded output, and redaction at service boundaries.

OpenClaw agent bindings help route requests, but they are not an authorization
system. Authorization must be enforced by the called service or adapter.

## Suggested implementation phases

### Phase 0: contracts and registry reconciliation

- Record OpenClaw in the canonical project/service registries.
- Define owners and trust boundaries for each proposed adapter.
- Define correlation-ID, audit, timeout, and error-envelope conventions.

### Phase 1: LLM Manager provider

- Add policy aliases and the OpenAI-compatible provider route.
- Verify streaming, cancellation, budget, privacy, and fallback behavior.
- Remove or disable the direct default route after successful cutover.

### Phase 2: read-only operations

- Add project, health, GPU, model, and job-status tools.
- Add bounded logs/error-summary queries through Banana Monitor.
- Build conformance and authorization tests for every tool.

### Phase 3: Dispatch bridge and briefing

- Add correlated asynchronous request/reply handling.
- Add scheduled briefing generation and delivery.
- Validate retry behavior without duplicate messages.

### Phase 4: domain workflows

- Add Creative Studio drafting and approved submission.
- Add read-only Life OS, Knowledge Cards, Code Indexer, and Home Assistant tools.
- Add Smart Assistant voice routing and local fallback.

### Phase 5: approved mutations

- Add narrowly scoped actions one at a time.
- Require confirmations and audit evidence.
- Exercise rollback, duplicate-call, timeout, and partial-failure cases.

### Phase 6: evaluation and optimization

- Build consented, sanitized task suites from real usage.
- Compare policy aliases on quality, latency, cost, and reliability.
- Feed accepted results into LLM Manager routing without letting OpenClaw alter
  production policy directly.

## Example scenarios

### Operational question

“Why is image generation slow?”

OpenClaw queries Creative Studio job state, LLM Manager leases and GPU
telemetry, and Banana Monitor health. It explains whether the cause is queue
depth, model loading, VRAM pressure, or a failed worker. It does not restart or
unload anything unless a separately authorized action is requested and
confirmed.

### Creative request

“Create three landscape concepts and send me the best one.”

OpenClaw drafts a structured Creative Studio job, obtains a resource/cost
preview, asks for confirmation if required, submits the job, and yields while
it runs. LLM Manager schedules the models across available GPUs. Creative
Studio owns outputs, and Dispatch delivers the completion notice and artifact
link.

### Daily briefing

At the configured time, OpenClaw collects bounded summaries from authoritative
services, synthesizes a short report through the appropriate LLM Manager alias,
and sends it through Dispatch. A failed source is labeled unavailable rather
than silently omitted.

### Voice request

“What needs attention today?”

Smart Assistant captures the request. OpenClaw combines approved read-only Life
OS and operational summaries, then returns a concise answer for speech. If the
orchestration path is unavailable, Smart Assistant falls back to its local
capabilities instead of blocking basic use.

## References

Local project documentation:

- `README.md`
- `docs/openclaw.md`
- `docs/model-manager.md`
- `/srv/2bananas/projects/creative-studio/docs/ARCHITECTURE.md`
- `/srv/2bananas/projects/dispatch/README.md`
- `/srv/2bananas/projects/banana-monitor/docs/API.md`
- `/srv/2bananas/projects/life-os/docs/life-os-design-plan.md`
- `/srv/2bananas/projects/smart-assistant/docs/README.md`
- `/srv/2bananas/projects/code-indexer/README.md`
- `/srv/2bananas/projects/2bananas-standards/ecosystem-use.md`

Upstream references:

- [OpenClaw automation](https://docs.openclaw.ai/automation)
- [OpenClaw TaskFlow](https://docs.openclaw.ai/automation/taskflow)
- [OpenClaw tools](https://docs.openclaw.ai/tools)
- [OpenClaw security](https://docs.openclaw.ai/gateway/security)
- [OpenClaw multi-agent routing](https://docs.openclaw.ai/concepts/multi-agent)
- [OpenClaw Comfy provider](https://docs.openclaw.ai/providers/comfy)
- [Home Assistant MCP server](https://www.home-assistant.io/integrations/mcp_server)
