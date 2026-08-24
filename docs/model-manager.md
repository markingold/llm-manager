# Machine-wide model and accelerator manager

> Implementation status — 2026-08-23
>
> The durable SQLite resource broker, versioned workload registry, topology and
> runtime discovery, profile/measurement APIs, allocation/lease fencing, lifecycle
> adapters, Creative Studio contracts, dashboard/resource telemetry, and dual-GPU
> placement controls are implemented. The manager now has a persistent audited
> kill switch and is **OFF by default on this host**. OFF preserves read-only
> telemetry/discovery and forbids scheduling or lifecycle mutation.
>
> This document remains the detailed design authority. Some later-phase targets—
> broad production profile evidence, long soak/fault campaigns, richer fairness,
> and automatic cross-project adoption—remain roadmap work. Do not read unchecked
> implementation-phase prose as proof that a capability is live; use
> `GET /resources/status`, `GET /resources/control`, and the current roadmap.

Status: Proposed implementation plan  
Last reviewed: 2026-08-06  
Primary systems: llm-manager, Creative Studio  
Target host: two NVIDIA RTX 3090 GPUs with 24 GiB VRAM each under WSL2

## 1. Purpose

Expand llm-manager from a text-model control plane into the authoritative,
machine-wide resource broker for every workload that consumes substantial GPU
VRAM or host RAM. The first non-text integration is Creative Studio, including
A1111, ordinary ComfyUI image workflows, MiniMax H3 video workflows, and WAN
Diffusers video workflows.

The resulting system must:

- Know which processes, models, and jobs occupy each physical GPU.
- Predict the VRAM and host-RAM envelope of a requested job using controlled
  benchmark measurements.
- Queue work that cannot safely fit instead of allowing an out-of-memory
  failure or service collision.
- Drain and unload idle, preemptible model servers when higher-priority work
  needs their resources.
- Never terminate an active inference or generation request as part of normal
  scheduling.
- Place independent workloads on separate GPUs when that improves utilization.
- Span an LLM across both GPUs only when the model requires it or benchmarks
  demonstrate a worthwhile performance benefit.
- Reconcile reservations, jobs, and service state after either application or
  the host restarts.
- Restore the desired set of warm services after temporary creative work
  releases its allocation.
- Explain every placement, queue, drain, and rejection decision to the operator.

This document is the implementation plan. It does not itself authorize or make
runtime, service, database, or configuration changes.

## 2. Scope

### 2.1 In scope

- Both physical RTX 3090 devices.
- Host RAM and swap when they constrain model loading or offloading.
- Existing llm-manager text slots and backends:
  - llama.cpp
  - vLLM
  - TabbyAPI
  - text-generation-webui (TGW)
- Creative Studio generation backends:
  - A1111
  - standard ComfyUI
  - isolated MiniMax H3 ComfyUI
  - WAN 2.2 Diffusers
- Future GPU-backed services registered through the same constrained runtime
  registry.
- Controlled resource benchmarking, production observation, scheduling,
  admission, lifecycle control, recovery, and operator visibility.

### 2.2 Out of scope

- Moving Creative Studio prompt composition, workflow construction, artifact
  storage, or media history into llm-manager.
- Proxying large image, video, or audio payloads through llm-manager.
- Arbitrary process execution or arbitrary systemd-unit control supplied by an
  API caller.
- Automatically downloading large models merely because a job requests one.
- Killing an active request to satisfy another request.
- Treating file size as an accurate substitute for measured runtime demand.
- Automatically lowering a safety estimate from uncontrolled production data.
- Clustering multiple physical hosts in the initial implementation. The data
  model should not prevent this later, but the first scheduler is single-host.

## 3. Current-state findings

The existing applications have useful local lifecycle features but do not share
one resource authority.

### 3.1 llm-manager

llm-manager currently provides:

- Static per-slot CUDA placement.
- vLLM GPU-memory utilization and tensor-parallel controls.
- llama.cpp GPU layer and tensor-split controls.
- Transactional model switching with readiness checking and rollback.
- A versioned SQLite runtime store.
- Local, OpenRouter, and OpenAI routing lanes.

It does not currently provide:

- A physical resource inventory shared with other applications.
- Durable resource requests, allocations, or fenced leases.
- Cross-service admission control.
- In-flight request draining as a scheduler primitive.
- Dynamic placement of a runtime on either GPU.
- Resource profiles for image and video generation.

### 3.2 Creative Studio

Creative Studio currently provides:

- Durable image/video job and artifact records.
- Per-engine image concurrency controls.
- An advisory video lease for the `gpu1-video` lane.
- H3 submission recovery through persisted Comfy prompt identifiers.
- H3 model unloading after a job.
- A1111 and ComfyUI image execution.
- WAN generation inside the Creative Studio API process.

The current video lease coordinates only Creative Studio video workers. Image
workers, text engines, embedding engines, standalone TGW, and other services do
not participate in it. Independent A1111 and ComfyUI semaphores can also admit
work on the same physical GPU.

WAN pipelines are cached in the API process. That prevents the global manager
from reliably reclaiming their GPU allocation and makes device reassignment
unsafe. WAN must ultimately run in an isolated worker or managed service with
explicit load, readiness, cancel, and unload behavior.

### 3.3 Observed host contention

During the architecture review, GPU 1 simultaneously hosted several of the
following services:

- MiniMax H3 ComfyUI
- vLLM embeddings
- standalone TGW
- A1111
- ordinary ComfyUI, whose intended CUDA isolation was not being applied

H3 and A1111 work overlapped, and recent A1111 and ordinary Comfy jobs showed
timeouts during this contention. H3 also placed substantial pressure on host
RAM. This is an admission-control problem, not merely an engine timeout problem.

The ordinary ComfyUI unit's GPU environment declaration must be corrected in
the stabilization phase, before dynamic scheduling is enabled.

### 3.4 Telemetry limitation under WSL2

`nvidia-smi` was observed hanging in the WSL DXG path while the GPUs were under
heavy load. A timed-out caller is not sufficient protection if the underlying
process remains stuck in an uninterruptible kernel wait. The new design must use
a single telemetry service with circuit breaking and must not launch an
unbounded series of `nvidia-smi` subprocesses.

## 4. Architectural decision

llm-manager becomes the resource control plane. Applications continue to own
their domain jobs.

```text
Creative Studio or another client
              |
              | resource request: workload + shape + priority
              v
     llm-manager resource broker
              |
              +-- resolve workload definition
              +-- select measured resource profile
              +-- choose device or device set
              +-- drain idle conflicts
              +-- prepare and verify runtime
              +-- issue fenced lease and endpoint
              |
              v
  Client executes against assigned runtime
              |
              +-- heartbeat / progress / cancel
              +-- completion and measurements
              v
     release, unload, and restore policy
```

Creative Studio remains authoritative for:

- Creative job inputs and validation.
- Prompt and workflow construction.
- Files, artifacts, provenance, and user-facing job history.
- Backend-specific output interpretation.
- Domain-level retries and cancellation requests.

llm-manager becomes authoritative for:

- Physical devices and their schedulable state.
- Runtime definitions and service lifecycle.
- Resource profiles and benchmark observations.
- Resource-request priority and admission.
- Device placement and co-residency decisions.
- Draining, preemption of idle services, and restoration.
- Resource leases and crash reconciliation.

The manager returns an endpoint and allocation to the client; it does not carry
the media bytes.

## 5. Core design principles

### 5.1 One physical resource authority

No GPU-heavy job may bypass the broker once its integration is enabled. Local
semaphores may still limit backend concurrency, but they cannot substitute for
the global allocation.

### 5.2 Fail closed for unknown demand

An unprofiled model or workload shape is initially exclusive. The scheduler may
run it only when conservative device and RAM capacity are available. It must not
assume that an unknown workload will fit alongside another resident model.

### 5.3 Active work is not preemptible

Normal scheduling may drain an idle service and stop or unload its model. It
must not cancel or kill an active text, image, or video request. Emergency
operator controls are separate, explicit, and audited.

### 5.4 Desired state differs from observed state

A model may be temporarily stopped for a video job while still being desired as
a warm service. The scheduler records both states and restores desired services
after pressure passes.

### 5.5 Verification, not assumption

After start, stop, unload, or model switch, the manager verifies the resulting
endpoint identity and resource release. A successful systemd command alone is
not sufficient.

### 5.6 Stable identities and fenced leases

Every allocation receives a monotonically increasing fencing token. A late
heartbeat or completion from an expired owner cannot mutate or release a newer
allocation.

### 5.7 Explainable scheduling

Every request exposes its current state and reason, such as:

- Waiting for GPU 1 to drain `llm-embed`.
- Waiting for active chat request 823 to finish.
- Rejected because the workload profile requires 27 GiB VRAM.
- Assigned GPU 0 because GPU 1 is reserved for H3.
- Running exclusively because this workflow has not been profiled.

## 6. Terminology

- **Device**: A physical GPU, CPU pool, host RAM pool, or future accelerator.
- **Runtime**: A managed server or worker process, such as vLLM, A1111, or H3
  ComfyUI.
- **Workload definition**: Versioned metadata describing how a class of work is
  prepared, checked, drained, and released.
- **Workload shape**: Inputs that affect resource use, such as model, dimensions,
  steps, frames, batch size, or context length.
- **Resource profile**: A measured resource envelope for a workload shape.
- **Request**: A client's durable request for capacity.
- **Allocation**: The scheduler's selected device set, profile, and runtime.
- **Lease**: Time-bounded authority to use an allocation.
- **Fencing token**: An allocation generation that prevents a stale lease holder
  from modifying newer state.
- **Resident service**: A loaded runtime consuming resources without current
  in-flight work.
- **Drain**: Reject or redirect new work and wait for existing work to finish.
- **Preemption**: Reclaim an idle resident service. It does not mean killing
  active work.
- **Desired service**: A service that policy intends to keep or restore warm.

## 7. Workload definition registry

The current backend/runtime registry should be extended with a versioned
workload registry. API clients select an allowlisted workload ID and provide
validated shape parameters. They never provide shell commands, unit names, or
filesystem paths for the manager to execute.

A workload definition should include:

```yaml
id: creative.h3.t2va
revision: 1
owner: creative-studio
kind: video
runtime_id: creative-h3-comfy
supported_devices:
  type: cuda
  count: 1
placement:
  exclusive_gpu: true
  physical_device_ids: [0, 1]
host_memory:
  exclusive: false
  minimum_available_mib: 36864
profile_dimensions:
  - width
  - height
  - frames
  - steps
  - mode
priority_class: creative-interactive
preemptible_when_idle: false
runtime:
  launch_strategy: systemd-template
  readiness_strategy: comfy-system-stats
  drain_strategy: comfy-queue
  unload_strategy: comfy-free
  identity_strategy: workflow-capabilities
release:
  warm_ttl_seconds: 0
```

Registry validation must ensure:

- IDs and revisions are immutable once used by an allocation.
- Referenced runtime definitions exist.
- Resource dimensions have schemas and bounds.
- Only allowlisted lifecycle adapters and systemd units are referenced.
- Readiness and identity strategies exist for the runtime type.
- A profile cannot claim a device topology the runtime cannot address.
- Secrets and user-supplied filesystem locations are prohibited.

Initial workload families should be:

- `llm.chat`
- `llm.intent`
- `llm.small`
- `llm.embedding`
- `creative.a1111.image`
- `creative.comfy.image`
- `creative.h3.t2va`
- `creative.h3.fl2va`
- `creative.h3.ref2va`
- `creative.wan.t2v`
- `creative.wan.i2v`

Individual checkpoints and workflow profiles remain versioned dimensions or
variants within those families rather than arbitrary runtime commands.

## 8. Resource model

### 8.1 Capacity tracked per GPU

- Total physical VRAM.
- Schedulable VRAM after driver and safety reserve.
- Observed used and free VRAM.
- Allocated predicted VRAM.
- Resident processes and runtime identities.
- Health and telemetry freshness.
- Temperature and power when available.
- Peer-access topology to the other GPU.
- Administrative state: online, draining, maintenance, or offline.

### 8.2 Host-level capacity

- Total and available RAM.
- Swap total and used.
- Allocated predicted host RAM.
- Per-runtime RSS/cgroup memory.
- Configurable minimum free-RAM reserve.
- I/O pressure when model loading becomes a bottleneck.

### 8.3 Resource accounting

The scheduler compares all three of the following:

1. Measured physical usage from telemetry.
2. Durable predicted allocations from the broker.
3. Runtime-reported state and in-flight work.

If these disagree, the scheduler uses the most conservative result and reports
the discrepancy. Unattributed GPU memory is treated as occupied until an
operator or discovery process identifies it.

### 8.4 Safety reserves

Initial configurable defaults should include:

- A per-GPU VRAM reserve for driver/runtime overhead.
- A host-RAM reserve that prevents normal scheduling from entering swap-heavy or
  OOM territory.
- A model-load transition reserve, because temporarily loading a replacement can
  consume more memory than either stable state.
- An additional uncertainty margin for profiles with few observations.

Exact values should be selected from baseline measurements rather than embedded
as permanent constants in code.

## 9. Profiling and benchmark subsystem

### 9.1 Objective

Build resource profiles from controlled runs so scheduling is driven by actual
behavior on this machine, with its specific drivers, WSL environment, backends,
models, and offload configuration.

### 9.2 Profile key

A profile must be keyed by all inputs that materially change resource use:

- Workload definition ID and revision.
- Runtime/backend ID and revision.
- Model identity and immutable revision or content fingerprint.
- Quantization and precision.
- Physical device count and assignment mode.
- Backend resource flags.
- Workload-shape bucket.
- Relevant software/driver environment fingerprint.

A profile becomes stale when one of these changes.

### 9.3 LLM benchmark dimensions

- Context-length buckets.
- Prompt and output token counts.
- Concurrency and batch size.
- KV-cache configuration.
- Quantization and GPU layer count.
- vLLM tensor-parallel size.
- llama.cpp tensor split.
- Cold load, idle residency, first token, and steady generation.
- Embedding batch size and sequence length.

### 9.4 Image benchmark dimensions

- Engine and checkpoint/workflow profile.
- Width, height, and total pixels.
- Batch size and batch count.
- Sampling steps and sampler.
- LoRA and ControlNet participation.
- Refiners, face restoration, and upscaling.
- Cold and warm model state.

Initial controlled cases should cover SDXL/JuggernautXL and each supported Flux
profile at common preview and final-output resolutions.

### 9.5 Video benchmark dimensions

- Backend and mode: text-to-video, image-to-video, first/last-frame, reference,
  and audio variants.
- Width and height.
- Frame count or duration.
- Sampling steps.
- Number and type of reference assets.
- Audio encoder/decoder participation.
- CPU-offload policy.
- Cold and warm state.

H3 and WAN should initially be treated as exclusive GPU workloads regardless of
their measured steady state. Their profiles still determine RAM admission and
which physical GPU is preferable.

### 9.6 Measurements

Each sample should record:

- Baseline VRAM and RAM before preparation.
- Peak and steady VRAM per GPU.
- Peak and steady host RSS/cgroup memory.
- Swap delta.
- Model-load time.
- Queue wait and execution latency.
- Time to first token/frame where meaningful.
- Throughput.
- Unload and memory-release latency.
- Post-release baseline difference.
- Runtime exit, timeout, OOM, or backend error.
- Telemetry completeness and confidence.

At least three successful samples should establish an initial profile. More
variable workloads should use enough samples to compute a useful high
percentile. The schedulable envelope is the measured p95 or maximum, whichever
is safer with the available sample count, plus a configurable margin.

### 9.7 Controlled versus production observations

Controlled benchmark samples may establish or lower an envelope after review.
Production observations may:

- Increase peak estimates automatically.
- Mark a profile unsafe after OOM or unexpected swap pressure.
- Suggest a re-benchmark.

Production observations must not automatically lower an envelope. Doing so can
create a feedback loop where one easy request makes a later hard request unsafe.

### 9.8 Benchmark safety

- Benchmarks run only in a declared maintenance window or against devices the
  broker has allocated exclusively.
- A benchmark has RAM, VRAM, duration, and output-size guards.
- The runner stops after OOM, host-memory danger, or repeated telemetry loss.
- Outputs may be minimal validation artifacts; Creative Studio remains the
  owner of any media that should be retained.
- Benchmark model downloads require a separate explicit operator action.

## 10. Telemetry architecture

### 10.1 Single collection path

All scheduler and dashboard consumers read a cached telemetry snapshot from one
collector. They do not independently call `nvidia-smi`.

### 10.2 Data providers

Provider priority should be:

1. Backend-native metrics and health endpoints.
2. Direct process/cgroup measurements for RAM and lifecycle.
3. A persistent GPU/NVML provider if stable under WSL.
4. A rate-limited `nvidia-smi` provider as a fallback.
5. An optional Windows-host bridge if Linux-side GPU telemetry remains
   unreliable.

Backend adapters should use information such as:

- ComfyUI system stats, queue, history, and `/free`.
- vLLM metrics and model identity.
- llama.cpp health, slots, model metadata, and metrics when enabled.
- A1111 progress, options, and memory endpoints where supported.
- TGW and Tabby health/model endpoints.

### 10.3 Circuit breaker

The GPU provider should have closed, open, and half-open states. After a timeout
or unhealthy probe:

- Stop spawning new probes for an increasing backoff interval.
- Serve the last known sample with a stale marker.
- Prevent new risky co-resident allocations while telemetry is stale.
- Permit safe completion and release of existing work.
- Attempt one bounded half-open probe after the backoff.

The collector must track and expose provider failures and stale age.

### 10.4 Telemetry confidence

Each resource sample receives a confidence level:

- `verified`: physical and backend sources agree.
- `partial`: one important source is unavailable.
- `stale`: the latest sample exceeds its freshness limit.
- `conflict`: sources materially disagree.

Dynamic co-residency requires `verified` telemetry. Exclusive scheduling may
continue with `partial` telemetry if conservative host protections remain
available. New work should queue under `stale` or `conflict` unless explicitly
safe.

## 11. Durable data model

Advance the llm-manager runtime schema through a normal, reversible migration.
Do not mix broker data into Creative Studio's database.

### 11.1 `resource_devices`

- `id`: stable ID such as `cuda:physical:0`
- `host_id`
- `kind`
- `physical_index`
- `uuid`
- `name`
- `total_memory_mib`
- `schedulable_memory_mib`
- `capabilities_json`
- `administrative_state`
- `health_state`
- `created_at`, `updated_at`

### 11.2 `runtime_definitions`

- `id`, `revision`
- `backend_type`
- `launch_adapter`
- `unit_template` or allowlisted launcher reference
- `endpoint_template`
- `readiness_adapter`
- `identity_adapter`
- `drain_adapter`
- `unload_adapter`
- `supported_device_counts_json`
- `configuration_fingerprint`
- `enabled`

### 11.3 `workload_definitions`

- `id`, `revision`
- `owner`
- `kind`
- `runtime_id`, `runtime_revision`
- `shape_schema_json`
- `placement_constraints_json`
- `default_priority_class`
- `lifecycle_policy_json`
- `enabled`

### 11.4 `resource_profiles`

- `id`
- workload/runtime/model identities and revisions
- normalized shape bucket
- device topology and backend flags
- sample count and confidence
- idle, steady, and peak VRAM per device
- idle, steady, and peak host RAM
- swap allowance
- cold-load and release timing
- safety margin
- environment fingerprint
- `valid_from`, `stale_at`, `invalidated_at`

### 11.5 `profile_measurements`

- `id`, `profile_id`
- `source`: controlled or production
- exact normalized input shape
- baseline, peak, steady, and release measurements
- latency and throughput
- outcome and error category
- telemetry confidence
- timestamps and retained raw sample reference

### 11.6 `resource_requests`

- `id`
- `client_id`
- `client_request_id` for idempotency
- workload ID and revision
- source job reference
- normalized shape JSON
- requested priority and deadline
- state and reason code
- cancellation state
- timestamps

The unique pair `(client_id, client_request_id)` prevents duplicate allocation
when a caller retries after a timeout.

### 11.7 `resource_allocations`

- `id`, `request_id`
- resource-profile ID
- device-set JSON
- predicted resource envelope
- runtime instance ID and endpoint
- placement score and explanation
- fencing token
- state
- timestamps

### 11.8 `resource_leases`

- `allocation_id`
- owner/client identity
- fencing token
- issued, heartbeat, expiry, and released timestamps
- lease state

### 11.9 `runtime_instances`

- stable instance ID
- runtime definition and revision
- device assignment
- model identity
- endpoint
- process/unit identity
- observed lifecycle state
- desired lifecycle state
- accepting-new-work flag
- in-flight count
- last activity and state-change timestamps

### 11.10 `preemption_events`

- request/allocation/runtime references
- action and reason
- before/after states
- verification result
- operator or scheduler actor
- timestamps

### 11.11 Migration requirements

- Back up the SQLite file before the schema migration.
- Use an exclusive migration transaction.
- Record a migration checksum and completion marker.
- Refuse to start against a newer unsupported schema.
- Make migration validation part of clean-host deployment tests.
- Preserve existing runtime sections and managed jobs.
- Provide an explicit rollback procedure for the pre-activation phase.

## 12. Resource broker API

The API should be versioned and use typed reason codes. Illustrative paths use
`/resources`; the implementation may place them under the project's existing
API version prefix.

### 12.1 Create a resource request

`POST /resources/requests`

```json
{
  "client_id": "creative-studio",
  "client_request_id": "video-job-1349-attempt-1",
  "source_job": {"kind": "video", "id": "1349"},
  "workload": {"id": "creative.h3.t2va", "revision": 1},
  "shape": {
    "profile_id": "minimax-h3-t2va",
    "width": 608,
    "height": 352,
    "frames": 75,
    "steps": 30
  },
  "priority_class": "creative-interactive",
  "deadline_at": null
}
```

The response is durable and may be immediately assigned or queued:

```json
{
  "request_id": "rq_...",
  "state": "WAITING",
  "reason": {
    "code": "WAITING_FOR_IDLE_RUNTIME",
    "message": "GPU 1 is waiting for llm-embed to become drainable"
  }
}
```

### 12.2 Observe and control a request

- `GET /resources/requests/{request_id}`
- `POST /resources/requests/{request_id}/cancel`
- `POST /resources/requests/{request_id}/heartbeat`
- `POST /resources/requests/{request_id}/complete`
- `POST /resources/requests/{request_id}/fail`
- `POST /resources/requests/{request_id}/reclaim-quarantined`

Heartbeat, completion, and failure calls must include the fencing token. A stale
token returns a conflict and cannot release the current allocation.

Operator quarantine reclamation also requires the fencing token and succeeds
only after the manager verifies that the backend has no active or pending work
and its unload boundary completes.

### 12.3 Allocation response

When ready, a request includes:

```json
{
  "request_id": "rq_...",
  "state": "READY",
  "allocation": {
    "id": "al_...",
    "fencing_token": 42,
    "devices": ["cuda:physical:1"],
    "runtime": {
      "id": "creative-h3-comfy-gpu1",
      "endpoint": "http://127.0.0.1:8189",
      "model_identity": "minimax-h3"
    },
    "lease_expires_at": "...",
    "profile_id": "rp_..."
  }
}
```

### 12.4 Operator and visibility API

- `GET /resources/topology`
- `GET /resources/allocations`
- `GET /resources/runtimes`
- `GET /resources/profiles`
- `GET /resources/profiles/{id}/measurements`
- `POST /resources/profiles/benchmarks`
- `POST /resources/devices/{id}/drain`
- `POST /resources/devices/{id}/maintenance`
- `POST /resources/runtimes/{id}/pin`
- `POST /resources/runtimes/{id}/unpin`

Dangerous operator actions must be explicit and audited. They should not share
the normal client allocation credential or API surface.

## 13. Request and allocation state machines

### 13.1 Request states

```text
SUBMITTED
  -> PLANNING
  -> WAITING
  -> DRAINING
  -> PREPARING
  -> READY
  -> RUNNING
  -> RELEASING
  -> RESTORING
  -> COMPLETED
```

Terminal alternatives are:

- `CANCELED`
- `REJECTED`
- `FAILED`
- `EXPIRED`

Every transition must be transactional, idempotent where retries are expected,
and recorded with a reason code.

### 13.2 Runtime states

- `ABSENT`
- `STARTING`
- `LOADING`
- `READY`
- `DRAINING`
- `IDLE`
- `UNLOADING`
- `STOPPING`
- `STOPPED`
- `FAILED`
- `UNKNOWN`

Observed state and desired state are stored separately.

### 13.3 Recovery invariants

After restart, the broker must:

1. Stop admitting new work while reconciliation runs.
2. Discover managed runtime processes and backend endpoints.
3. Compare observed processes with durable instances and allocations.
4. Validate fencing tokens and lease freshness.
5. Reattach to resumable work where the client and backend confirm identity.
6. Expire orphaned leases only after verifying that their work is no longer
   active.
7. Mark uncertain resources occupied rather than immediately reallocating them.
8. Resume scheduling after the topology reaches a consistent state.

## 14. Scheduling algorithm

### 14.1 Admission sequence

For each request:

1. Validate the workload definition and shape.
2. Resolve a current resource profile.
3. If no profile exists, apply the conservative exclusive profile.
4. Enumerate compatible device sets.
5. Exclude offline, maintenance, unhealthy, or insufficient-confidence devices.
6. Account for observed use, durable allocations, unattributed memory, and
   safety reserves.
7. Identify conflicts that are idle and preemptible.
8. Score immediately available and drainable placements.
9. Allocate atomically or record a specific wait/rejection reason.
10. Prepare the runtime and verify exact identity.
11. Issue the lease only after readiness and capacity verification.

### 14.2 Placement scoring

Prefer, in order:

1. A compatible already-warm runtime with safe headroom.
2. A free device requiring no preemption.
3. A device with only idle, low-cost, preemptible residents.
4. A placement that temporarily redirects text traffic to a remote provider.
5. A multi-GPU placement when explicitly required or benchmark-justified.

The score should consider:

- Expected queue completion time.
- Cold-load and restoration cost.
- Number and importance of services displaced.
- Remote fallback availability and estimated cost.
- VRAM fragmentation and uncertainty.
- Host-RAM pressure and model offloading.
- User priority and request age.
- Device affinity from benchmark performance.

The scheduler must persist the score components and human-readable explanation.

### 14.3 Priority policy

Initial priority classes, highest first:

1. `operator-emergency`
2. `interactive-active`
3. `creative-interactive`
4. `text-interactive`
5. `evaluation`
6. `batch`
7. `benchmark`

Priority affects queued work and idle-service reclamation. It does not authorize
termination of active work. Aging should gradually raise long-waiting requests
within bounded limits to prevent starvation.

### 14.4 Queue fairness

- Use priority plus aging, not strict FIFO alone.
- Avoid repeatedly bypassing a large request with small requests.
- Allow backfilling only when it cannot delay the reserved start window of an
  older request.
- Expose estimated blockers rather than promising an unreliable exact start
  time initially.

### 14.5 Transactional allocation

Placement selection, resource reservation, allocation creation, and fencing
token issuance occur in one SQLite transaction. Lifecycle actions happen after
reservation. If preparation fails, the allocation rolls back to a safe terminal
state and releases only resources associated with its fencing token.

## 15. Draining, preemption, and restoration

### 15.1 Defining idle

A runtime is idle only when all of the following are true:

- It is not accepting an active streamed or non-streamed request.
- Its manager-maintained in-flight counter is zero.
- Its backend-native active/queued count is zero where available.
- Its last activity exceeds the configured idle grace period.
- It is not pinned by an operator.
- It is not involved in an unresolved recovery state.

Time since the last HTTP request alone is insufficient.

### 15.2 Drain flow

1. Mark the runtime as not accepting new local work.
2. Make the text router choose another local lane or remote fallback.
3. Wait for in-flight work to reach zero.
4. Recheck backend-native queue state.
5. Invoke the allowlisted unload or stop operation.
6. Verify endpoint/model state.
7. Verify expected VRAM and RAM release.
8. Mark the resource available or fail the requesting allocation safely.

### 15.3 Restoration flow

1. Determine whether the displaced runtime is still desired.
2. Observe any newly queued higher-priority work before reloading it.
3. Respect warm-TTL and anti-thrashing cooldowns.
4. Start it on the desired or newly selected device.
5. Verify exact model identity and readiness.
6. Re-enable local routing.

### 15.4 Anti-thrashing protections

- Minimum runtime residency after load unless capacity is urgently required.
- Cooldown after repeated load/unload cycles.
- Warm TTL for likely follow-up jobs.
- Batch nearby jobs with the same expensive model when priority permits.
- Do not restore a low-priority service if another queued job will immediately
  evict it.

## 16. Recommended dual-3090 operating policy

### 16.1 Baseline layout

| Workload | Baseline placement | Policy |
|---|---|---|
| Primary interactive chat | GPU 0 | Desired warm; generation workloads may not evict it |
| Intent/small text models | GPU 0, on demand | Share the LLM lane; do not spill into the generation lane |
| Embeddings | GPU 0 | Keep text inference isolated from generation; retain CPU benchmarking as a future optimization |
| A1111/Comfy images | GPU 1 | Share the generation lane only with an explicitly safe profile |
| H3 video | GPU 1, exclusive while active | Drain other generation residents first; never evict GPU 0 text inference |
| WAN video | GPU 1, exclusive while active | Isolated process; unload after job initially |
| Standalone TGW | GPU 0, on demand | Public binding remains an operator decision; runtime is preemptible |
| Very large LLM | Both GPUs | Explicit policy only, never an incidental scheduler choice |

### 16.2 Video admission

H3 and WAN should receive exclusive use of physical GPU 1. Before
admission, the scheduler must also verify enough host-RAM headroom for model
loading and offloading. A video allocation must drain A1111, ordinary Comfy,
or another video runtime on GPU 1. It must not place video work on GPU 0 or
drain chat, intent, small-model, or embedding services to make room.

### 16.3 Image admission

Image jobs use the GPU 1 generation lane:

- Do not overlap an image job with video on the same GPU.
- Do not run A1111 and standard Comfy on the same GPU merely because each has a
  separate semaphore.
- Permit same-GPU co-residency only for explicitly benchmarked combinations.

### 16.4 Embedding lane

Benchmark BGE-small embeddings on CPU for latency, throughput, RAM use, and
concurrency. If CPU service meets the local embedding service-level objective,
make CPU its default placement and release the permanent GPU 1 reservation. A
short-lived GPU embedding allocation can remain available for unusually large
batches if measurement justifies it.

### 16.5 Remote text fallback

When a local text service drains for creative work:

- New requests follow the configured local fallback chain first.
- They then use the applicable OpenRouter/free/paid or frontier policy.
- The routing response and audit record should disclose that local capacity was
  temporarily preempted.
- Budget controls continue to apply; resource pressure never bypasses them.

## 17. Multi-GPU LLM policy

Spanning an LLM across both 3090s consumes the entire local accelerator pool and
can prevent all creative work. It should therefore be a distinct workload class.

### 17.1 Eligibility

A two-GPU allocation is eligible only when:

- The requested model cannot meet its context/concurrency target on one GPU; or
- A controlled benchmark shows a meaningful throughput or latency improvement;
  and
- No active work occupies either GPU; and
- The request's policy permits full-machine allocation.

### 17.2 Backend strategies

- vLLM tensor parallelism with a verified tensor-parallel size of two.
- llama.cpp tensor splitting with a benchmarked layer/tensor distribution.
- Other backends only after their device mapping and served-model identity are
  added to the runtime registry.

### 17.3 Required benchmarks

- Single-GPU quantized alternative versus two-GPU model.
- Load time and time to first token.
- Tokens per second for representative context lengths.
- Concurrent-request throughput.
- VRAM distribution and host-RAM use.
- P2P topology and effective inter-GPU transfer performance under WSL.
- Cost of displacing and restoring creative runtimes.

The scheduler should not infer that two GPUs are faster merely because the
backend supports tensor parallelism.

## 18. Runtime lifecycle adapters

Each runtime type needs an explicit adapter with the same semantic operations:

- `discover()`
- `start(device_set, model, runtime_options)`
- `readiness()`
- `identity()`
- `active_work()`
- `begin_drain()`
- `cancel_drain()`
- `unload()`
- `stop()`
- `released_resources()`
- `recover()`

### 18.1 systemd strategy

GPU placement is fixed at process start through `CUDA_VISIBLE_DEVICES` for most
runtimes. Dynamic placement should use reviewed, parameterized service templates
or allowlisted generated environment files rather than editing shared units for
each job.

Examples:

- `creative-comfy@gpu0.service`
- `creative-comfy@gpu1.service`
- `creative-h3@gpu0.service`
- `creative-h3@gpu1.service`
- managed LLM runtime instances keyed by slot and device assignment

The exact naming may differ, but one instance must have one unambiguous physical
device mapping and endpoint. Ports must be allocated deterministically and
checked for conflicts.

### 18.2 WAN isolation

Move WAN Diffusers out of the Creative Studio API process. Its managed worker
must:

- Accept one durable submitted job or an internal job reference.
- Expose health, exact model identity, progress, and active job identity.
- Support cooperative cancellation where the pipeline permits it.
- Explicitly delete/unload the pipeline and release CUDA memory.
- Exit cleanly if complete release cannot be verified.
- Persist enough job identity for Creative Studio recovery.

### 18.3 H3 lifecycle

Retain the isolated Comfy deployment and persisted Comfy prompt ID. Replace its
hard-coded logical GPU lane with the broker allocation. Continue unloading after
each job until warm consecutive-job profiling proves a safe RAM/VRAM transition
and a warm-TTL policy is approved.

### 18.4 A1111 and standard Comfy

Integrate both initially so no existing path bypasses the broker. Prefer future
workflow investment in standard ComfyUI and progressively retire A1111 only
after its required workflows, settings, and output behavior have replacements.

## 19. Creative Studio integration

### 19.1 Client library

Add a small typed llm-manager resource client inside Creative Studio. It should
support:

- Idempotent request creation.
- Status polling or server-sent events if later justified.
- Heartbeat with fencing token.
- Completion, failure, and cancellation.
- Clear distinction between manager outage, queued capacity, rejected shape,
  and backend failure.

It must not log secrets, generated prompt contents unnecessarily, or private
asset paths. Source job IDs and normalized workload shapes are sufficient.

### 19.2 Image dispatcher changes

Before invoking A1111 or ComfyUI:

1. Resolve the Creative Studio job as it does today.
2. Submit the corresponding resource request.
3. Store the manager request/allocation IDs in job runtime metadata.
4. Remain in a resource-wait state until `READY`.
5. Use only the assigned endpoint.
6. Heartbeat while running.
7. Complete or fail the allocation in `finally`-equivalent cleanup.

Per-engine semaphores remain backend guards but no longer decide physical
concurrency.

### 19.3 Video worker changes

Replace the local `video_resource_leases` authority with the manager lease.
During migration, the local table may mirror the global allocation for backward
compatibility, but it must not independently admit work.

Persist:

- Resource request ID.
- Allocation ID and fencing token.
- Assigned physical devices.
- Runtime endpoint and exact backend identity.
- Existing Comfy prompt ID or WAN worker job ID.

### 19.4 User-visible states

Creative Studio should distinguish:

- Queued in the domain job queue.
- Waiting for accelerator capacity.
- Draining an idle conflicting runtime.
- Loading the assigned creative runtime.
- Generating.
- Releasing resources.
- Restoring displaced services.

Creative job success must not depend on restoration succeeding. Restoration
failure is an llm-manager operational alert, not a retroactive creative-job
failure.

### 19.5 Manager-unavailable policy

Default behavior is fail closed:

- Existing active work may finish if its lease and backend remain valid.
- New GPU-heavy work queues with `RESOURCE_MANAGER_UNAVAILABLE`.
- Creative Studio does not silently call a fixed GPU endpoint.
- A documented manual emergency override may permit direct mode, but must be
  temporary, prominent in both dashboards, and operator-controlled.

## 20. Cancellation and failure behavior

### 20.1 Queued cancellation

Cancel the durable request without preparing a runtime. No allocation is issued.

### 20.2 Preparation cancellation

Finish or roll back the current lifecycle step, release only the matching fenced
allocation, and restore any displaced desired services.

### 20.3 Running cancellation

The domain application owns the cooperative backend cancel request. The manager
keeps the allocation until the backend reports no active work and resource
release is verified. Cancellation acknowledgment does not immediately make the
GPU schedulable.

### 20.4 Client crash

An expired heartbeat begins reconciliation, not blind reuse. The manager checks
the backend's active job identity. It may extend a recovery grace period for a
confirmed active job, or clean up an orphaned runtime after confirming work has
stopped.

### 20.5 Manager crash

Durable requests, allocations, fencing tokens, desired runtime states, and
backend job identities allow reconciliation. No resource is considered free
merely because its in-memory scheduler task disappeared.

### 20.6 Backend crash or OOM

- Record the profile and exact workload shape as unsafe.
- Increase the conservative envelope or invalidate the profile.
- Release resources only after process and memory verification.
- Preserve Creative Studio's domain error and retry semantics.
- Apply bounded restart policy; do not loop model loads under memory pressure.

## 21. Security and safety boundaries

- Bind broker and managed inference control endpoints to loopback unless an
  existing documented operator decision says otherwise.
- Keep standalone TGW's public unauthenticated binding as the current operator
  decision, but do not expose manager control operations through it.
- Authenticate application-to-manager resource calls using a local service
  credential or equivalent host-bound mechanism when the security phase begins.
- Never accept arbitrary commands, unit names, environment keys, filesystem
  paths, or endpoint URLs from resource clients.
- Validate every workload shape against a bounded schema.
- Use allowlisted model identities and managed roots.
- Redact credentials and sensitive prompts from allocation and telemetry logs.
- Use lease tokens only for the allocation they fence.
- Separate normal client operations from dangerous operator controls.
- Audit maintenance, forced stop, pin, unpin, and emergency bypass actions.
- Apply request size, rate, and queue-count limits.

## 22. Observability and dashboards

### 22.1 llm-manager dashboard

Add a resource view containing:

- One card per physical GPU with total, observed, allocated, and reserved VRAM.
- Host RAM and swap state.
- Telemetry freshness/confidence.
- Resident runtimes, exact models, device assignments, and in-flight counts.
- Queued requests, priorities, age, predicted envelopes, and blocker reasons.
- Active allocations and lease heartbeat state.
- Predicted versus actual usage for current and recent jobs.
- Desired services awaiting restoration.
- Profile status: measured, conservative, stale, or unsafe.
- Operator drain, maintenance, pin, and benchmark controls.

### 22.2 Creative Studio dashboard

Add resource state to existing job cards:

- Waiting reason.
- Assigned GPU and runtime.
- Expected resource envelope.
- Manager request/allocation reference.
- Whether another service is draining or being restored.

### 22.3 Metrics and logs

Metrics should cover:

- Queue length and wait time by workload and priority.
- Allocation and preparation duration.
- Runtime load, drain, unload, and restoration duration.
- Preemption and remote-fallback counts.
- Profile prediction error.
- VRAM/RAM high-water marks.
- Lease expiry and reconciliation counts.
- Telemetry failures and stale duration.
- OOM, backend crash, and rejected request counts.
- GPU utilization and idle residency when telemetry supports it.

Structured events must carry request, allocation, runtime, source-job, and
fencing identifiers without including secrets.

## 23. Configuration

Configuration should express policy rather than hard-code it in the scheduler.
Expected groups include:

- Device safety reserves.
- Host-RAM and swap limits.
- Telemetry intervals, timeouts, and circuit-breaker backoff.
- Priority classes and aging.
- Idle grace, warm TTL, cooldown, and restoration policy.
- Remote routing behavior during local preemption.
- Workload/runtime registry locations.
- Profile confidence and uncertainty margins.
- Lease TTL, heartbeat, and recovery grace periods.
- Benchmark maintenance windows and guardrails.
- Emergency direct-mode behavior.

Configuration files require explicit schema versions and migrations. Runtime
state belongs in SQLite, not in high-churn flat files.

## 24. Implementation phases

Each phase should be delivered as small commits with tests and documentation.
Automatic preemption remains disabled until the relevant acceptance gate passes.

Delivery status as of 2026-08-23:

- Phases 0–4: core data model, API, discovery, profiling, broker, Creative Studio
  client contract, and guarded lifecycle flows are implemented.
- Phase 5: device-aware runtime/placement foundations are implemented; broad
  production profile evidence and movable-runtime soak coverage remain incomplete.
- Phase 6: per-slot controls and explicit multi-device reservations exist; the
  comparative dual-3090 benchmark/policy gate remains incomplete.
- Phase 7: CI, clean-host assets, kill switch, migrations, UI, and many fault tests
  exist; fresh-host GPU validation, backup/restore rehearsal, and sustained mixed
  workload soak remain release work.

### Phase 0: preserve current work and stabilize discovery

Tasks:

1. Inventory and checkpoint the existing dirty worktrees in llm-manager and
   Creative Studio without mixing unrelated changes.
2. Capture the live systemd units and intended device mappings.
3. Correct ordinary ComfyUI's malformed CUDA environment declaration.
4. Register every currently managed and unmanaged VRAM resident.
5. Add read-only topology and runtime discovery.
6. Introduce the single telemetry collector and circuit breaker.
7. Report unattributed memory and configuration conflicts.

Acceptance criteria:

- Every known runtime maps to an exact physical GPU or is marked unknown.
- Standard ComfyUI receives its intended explicit CUDA mapping.
- Dashboard/API resource data remains responsive when GPU telemetry fails.
- Repeated telemetry timeouts cannot create an unbounded number of probes.
- No automatic service drain or stop is enabled.

### Phase 1: resource profiles and controlled benchmarks

Tasks:

1. Add workload/runtime definitions and validation.
2. Add resource-profile and measurement migrations.
3. Build benchmark orchestration with exclusive maintenance allocations.
4. Profile current LLM, embedding, image, H3, and available WAN workloads.
5. Benchmark CPU embeddings.
6. Add environment fingerprints and profile invalidation.
7. Display predicted versus actual resource use.

Acceptance criteria:

- Each supported workload resolves to a measured or conservative profile.
- H3/WAN remain exclusive regardless of incomplete measurements.
- OOM and telemetry failure stop a benchmark safely.
- A backend/model/configuration revision invalidates incompatible profiles.
- Benchmark results are reproducible and reviewable.

### Phase 2: durable broker and scheduler

Tasks:

1. Add request, allocation, lease, runtime-instance, and event migrations.
2. Implement typed request and operator APIs.
3. Implement atomic placement and fencing tokens.
4. Implement priority, aging, fairness, and explicit reason codes.
5. Implement heartbeat, completion, cancellation, and expiry.
6. Implement startup reconciliation without lifecycle mutation initially.
7. Add scheduler dry-run/explain mode.

Acceptance criteria:

- Concurrent exclusive requests cannot overlap a device.
- Retried client requests are idempotent.
- Stale fencing tokens cannot release new allocations.
- Restart reconciliation preserves or safely quarantines uncertain resources.
- Every wait, rejection, and placement has an inspectable explanation.

### Phase 3: Creative Studio admission integration

Tasks:

1. Add the typed manager client.
2. Integrate A1111 and standard Comfy image paths.
3. Integrate H3 and WAN video paths.
4. Persist allocation identity in Creative Studio job metadata.
5. Replace local video-lease admission with global admission.
6. Add resource-wait UI and truthful status transitions.
7. Add the guarded emergency direct-mode switch.

Acceptance criteria:

- No integrated creative GPU job starts without a valid allocation.
- A1111 and Comfy semaphores cannot cause physical-GPU overcommitment.
- A manager outage queues new work instead of bypassing admission.
- Creative jobs remain recoverable through API and manager restarts.
- Existing artifact and prompt ownership remains in Creative Studio.

### Phase 4: lifecycle, drain, preemption, and restoration

Tasks:

1. Add runtime lifecycle adapters.
2. Track manager and backend in-flight counts.
3. Integrate text-router drain and remote fallback.
4. Verify unload and memory release.
5. Restore desired runtimes with cooldown and anti-thrashing policy.
6. Make embedding placement CPU-first if benchmarks pass.
7. Make standalone TGW opportunistic/on-demand.

Acceptance criteria:

- Active requests are never killed by normal scheduling.
- An idle LLM can drain for H3 and later restore automatically.
- New text requests use policy-controlled fallback during the drain.
- The creative lease is issued only after resource release and backend readiness.
- Restoration failure alerts the operator without changing a successful creative
  job to failed.

### Phase 5: dynamic GPU placement and isolated creative runtimes

Tasks:

1. Create device-parameterized runtime instances and deterministic endpoints.
2. Allow standard Comfy and H3 to run on either eligible GPU.
3. Isolate WAN in a managed worker with explicit unload.
4. Add least-cost device placement.
5. Add warm TTL and same-model job batching.
6. Enable separately benchmarked safe co-residency combinations.

Acceptance criteria:

- A creative runtime can move GPUs without editing shared configuration.
- WAN memory can be reclaimed without restarting Creative Studio's API.
- Independent work can use both GPUs concurrently when profiles allow it.
- Same-GPU concurrency is impossible unless explicitly profile-approved.
- Port, device, and served-model identities are verified before lease issuance.

### Phase 6: multi-GPU LLM placement

Tasks:

1. Detect and record peer topology and effective transfer behavior.
2. Benchmark vLLM tensor parallelism across both cards.
3. Benchmark llama.cpp tensor splits.
4. Add explicit two-GPU workload definitions and policy gates.
5. Include full-machine displacement/restoration cost in placement scoring.

Acceptance criteria:

- Two-GPU placement is never selected for an ordinary single-GPU request.
- Selected layouts meet a documented capacity or performance objective.
- Both devices are fenced atomically.
- Creative jobs queue safely while a full-machine allocation is active.
- Release and restoration are verified on both devices.

### Phase 7: hardening and beta readiness

Tasks:

1. Exercise manager, client, backend, and host crash recovery.
2. Add telemetry-outage, hung-process, OOM, stale-lease, and disk-full tests.
3. Add scheduler concurrency and starvation load tests.
4. Add clean-host systemd/configuration validation.
5. Add backup, migration, rollback, and disaster-recovery runbooks.
6. Add dashboards, alerts, audit views, and maintenance controls.
7. Run a sustained mixed text/image/video soak test.

Acceptance criteria:

- No tested crash produces overlapping valid leases.
- Orphaned work is recovered, quarantined, or safely failed with an explanation.
- Scheduler state survives service and host restarts.
- A clean installation creates valid, isolated service instances.
- Mixed workloads run for the agreed soak period without OOM, silent bypass, or
  unbounded queue starvation.

## 25. Test strategy

### 25.1 Unit tests

- Workload-shape normalization and validation.
- Resource-envelope arithmetic and safety margins.
- Placement scoring and deterministic tie-breaking.
- Priority aging and backfill rules.
- State-transition validation.
- Fencing-token checks.
- Telemetry confidence and circuit-breaker behavior.
- Profile invalidation and environment fingerprinting.
- Secret/path/command rejection.

### 25.2 Database tests

- Fresh schema creation.
- Upgrade from the current runtime schema.
- Rollback before activation.
- Transaction collision across multiple API workers.
- Idempotent request creation.
- Lease expiry and stale completion.
- Restart reconciliation fixtures.

### 25.3 Contract tests

- Creative Studio request, poll, heartbeat, complete, fail, and cancel flows.
- Typed queue/rejection reasons.
- Assigned endpoint and physical-device identity.
- Manager unavailable behavior.
- Duplicate client retry behavior.
- Client and server schema-version compatibility.

### 25.4 Lifecycle integration tests

- Drain an idle llama.cpp runtime and restore it.
- Refuse to drain with an active request.
- Verify vLLM, llama.cpp, Tabby, TGW, A1111, and Comfy identities.
- Verify memory release after unload/stop.
- Recover from start success with readiness failure.
- Recover from a process that exits without releasing GPU memory promptly.

### 25.5 End-to-end scenarios

1. Chat is idle on GPU 0; H3 is requested; chat drains, H3 runs on GPU 0,
   remote text fallback remains available, and chat restores.
2. Chat is active on GPU 0; image is active on GPU 1; H3 waits without killing
   either job.
3. Two independent image jobs run on separate GPUs with safe RAM headroom.
4. A same-GPU image/video request is rejected or queued without an approved
   co-residency profile.
5. llm-manager restarts while H3 has a persisted Comfy prompt ID.
6. Creative Studio restarts while its lease and backend job remain active.
7. A stale client attempts to complete an allocation after reassignment.
8. GPU telemetry becomes stale during active work.
9. Backend unload succeeds at the API level but VRAM does not return.
10. A two-GPU LLM blocks creative admission and releases both devices together.

### 25.6 Soak and fault testing

- Mixed interactive text, embeddings, images, and video.
- Repeated warm/cold transitions.
- Queue aging and batch backfill.
- Service and API restarts at each state transition.
- Network timeouts on loopback backend APIs.
- Low host RAM and growing swap.
- Disk pressure affecting model load and artifact output.
- Hung telemetry provider.

## 26. Rollout and rollback

### 26.1 Rollout flags

Use independent feature flags for:

- Read-only discovery.
- Profile collection.
- Broker request creation.
- Creative image admission.
- Creative video admission.
- Automatic drain/preemption.
- Dynamic placement.
- Multi-GPU placement.

Each flag progresses through observe, enforce-without-mutation, and active modes
where appropriate.

### 26.2 Shadow scheduling

Before enforcement, feed real request shapes into a shadow scheduler. Compare
its predicted placements and envelopes with actual fixed-layout execution. Use
the results to detect incorrect profiles or policy surprises.

### 26.3 Rollback principles

- Disable new admission before altering existing allocations.
- Let active jobs finish when safe.
- Restore the known static service layout from versioned configuration.
- Preserve broker history for diagnosis.
- Do not downgrade a migrated database until compatibility and backup checks
  pass.
- Emergency direct mode is an operator-controlled last resort, not an automatic
  rollback behavior.

## 27. Documentation deliverables

Implementation should update or add:

- API contract and example requests.
- Runtime/workload registry reference.
- Resource-profile and benchmark guide.
- Scheduler policy guide.
- Creative Studio integration contract.
- Operator GPU-pressure and stuck-job runbooks.
- Telemetry failure runbook for WSL2.
- Migration, backup, and rollback runbook.
- Clean-host installation and systemd validation guide.
- Dashboard and reason-code glossary.

## 28. Recommended policy decisions

The implementation should proceed with these defaults unless explicitly
changed:

1. Never interrupt active work during normal scheduling.
2. Permit video to reclaim GPUs from idle local text services.
3. Route new text requests through configured remote fallback while a local
   service is drained; retain all budget controls.
4. Restore primary chat automatically after creative pressure passes.
5. Prefer CPU embeddings if their controlled benchmark meets the service-level
   objective.
6. Keep standalone TGW's current public binding, but make its model residency
   opportunistic and preemptible.
7. Treat H3 and WAN as exclusive single-GPU workloads initially.
8. Permit concurrent image/video work only on separate physical GPUs until a
   same-GPU combination is explicitly benchmarked and approved.
9. Make two-GPU LLM allocation an explicit workload policy.
10. Queue new GPU-heavy work when the broker is unavailable.
11. Integrate A1111 as a legacy runtime while continuing toward ComfyUI
    consolidation.
12. Keep automatic preemption disabled until Phases 0 through 3 pass their
    acceptance criteria.

## 29. Definition of done

The expansion is production-ready when:

- llm-manager reports and controls every supported VRAM-using runtime on the
  host.
- Every integrated job has a durable, fenced allocation before GPU execution.
- Resource estimates come from versioned measurements with conservative
  fallback behavior.
- The scheduler safely uses both 3090s independently and can explicitly reserve
  both for a qualified LLM.
- Idle local models can drain and restore without interrupting active requests.
- Image and video workloads cannot collide with untracked text or embedding
  residents.
- Host RAM and swap are admission constraints, not merely dashboard metrics.
- Restarts and expired leases cannot create double allocation.
- The operator can understand why work is waiting, placed, drained, rejected, or
  restored.
- Telemetry failure degrades scheduling conservatively and does not destabilize
  the host.
- Clean-host deployment, mixed-workload soak, recovery, and rollback tests pass.

## 30. Implementation starting point

Before Phase 0 code changes, inspect and checkpoint the existing uncommitted
work in both llm-manager and Creative Studio. The resource-manager work should
then begin with read-only discovery, registry schemas, telemetry isolation, and
the ordinary ComfyUI device-mapping correction. This creates trustworthy
observability before any scheduler is allowed to move or unload a model.
