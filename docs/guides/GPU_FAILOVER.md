# GPU failover and runtime handoff

The resource broker treats each physical GPU as an independently health-checked
device. Identity is based on NVIDIA UUID, while `cuda:physical:0` and
`cuda:physical:1` remain stable application-level names.

## Scheduling behavior

- A GPU is schedulable only after a fresh device-specific telemetry probe.
- A lost or unobserved GPU never contributes its configured capacity.
- Chat, A1111, ComfyUI, H3, and WAN workloads can use either healthy GPU when a
  concrete per-device runtime exists.
- Local router chat acquires a fenced `llm.chat` lease. If its normal GPU is
  unavailable, the broker drains an idle image runtime and starts the chat
  runtime on the surviving GPU.
- An exclusive image or video request can likewise drain an idle local LLM.
  API-level model unload is followed by a systemd stop and a fresh memory
  observation before another workload is admitted.
- Production VRAM profiles record workload growth above the pre-allocation
  baseline. Stale or partial samples remain available for diagnostics but do
  not increase admission requirements.
- ComfyUI unloads receive a bounded settling period before systemd termination
  so model-patcher cleanup can finish without racing process shutdown.
- Runtime discovery verifies the configured systemd unit before accepting a
  loopback readiness endpoint. A legacy process on the same port cannot make a
  stopped managed unit appear ready.

## Operator states

`GPU_LOST` means a configured card explicitly reported a lost-device failure.
`NO_HEALTHY_GPU` means no eligible card has current schedulable telemetry.
`DRAINING_IDLE_RUNTIMES` means the broker has stopped a conflicting runtime and
is verifying release. `RUNTIME_NOT_READY` means the selected unit is starting
or failed its active CUDA/model readiness check.

Requests remain queued during recoverable capacity and health conditions.
Static configuration failures are reported by the runtime unit and do not enter
an unbounded restart loop.

## Host units

Install the Creative Studio units with
`run/install_model_manager_runtimes.sh` from that project. Install the host
LLM units from `deploy/systemd/host`. The legacy `sd-webui.service` and
`comfyui.service` units must remain disabled; their replacements are the
per-GPU `creative-studio-*` units owned by the broker.

Each managed GPU unit runs `run/cuda_preflight.py` in its engine environment.
The preflight performs an actual PyTorch CUDA allocation and exits quickly when
the assigned UUID is not usable.
