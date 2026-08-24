# Model hosting

The versioned component registry is the runtime authority for installed software,
supported formats/tasks, launch commands, readiness endpoints, and served-model
identity rules. `GET /components` reports what is actually usable on this host;
`GET /backends` provides backend-specific diagnostics.

## Integrated local backends

| Backend | Primary formats | Tasks | Readiness | Status notes |
|---|---|---|---|---|
| llama.cpp | GGUF | chat, completions | `GET /v1/models` | First-class direct `llama-server`; good for portable quantized models |
| vLLM | Transformers, AWQ, GPTQ, LoRA | chat, completions, embeddings, classification, reranking | `GET /v1/models` | Preferred high-throughput and embedding lane; per-slot GPU memory and tensor parallel controls |
| TGW | EXL3, GGUF, Transformers | chat, completions | `GET /v1/models` | Compatibility/UI lane; API-only slot launchers and optional standalone WebUI/API |
| TabbyAPI | EXL2, EXL3 | chat, completions | `GET /v1/model` | Experimental; exact upstream revision is pinned and its command/config must be explicit |

Capabilities fail closed. A model is listed for a slot only when inspection finds
the required capability and at least one currently available backend supports its
format and task. This is why an empty intent or embedding dropdown can indicate a
backend/metadata problem rather than a browser bug.

## Slot intent

| Slot | Default port | Required capability | Typical backend |
|---|---:|---|---|
| chat | 8500 | chat | llama.cpp, TGW, or vLLM |
| intent | 8501 | chat/classification workload | small local backend; intentionally empty is valid |
| small | 8502 | chat | inexpensive local model |
| embed | 8503 | embeddings | vLLM with a real embedding checkpoint |

Slot backend, GPU device, context length, llama.cpp parallelism/fit behavior, vLLM
GPU utilization, and tensor-parallel settings are explicit configuration—not
inferred from a directory name alone.

## Model lifecycle

Switch/load is transactional:

1. validate model path, inspected capability, backend compatibility, and backend availability
2. stage the active symlink and slot runtime settings
3. perform native lifecycle or restart the slot
4. poll the backend readiness contract
5. verify the exact expected served-model identity
6. commit, or restore the prior link/config/runtime and verify rollback

Native Tabby loading is used only when configured and selected. vLLM LoRA serving
requires a real base-model-aware adapter definition. Adapter directories are not
exposed as standalone models without that lifecycle metadata.

## GPU placement

Single-card slots use their configured device. vLLM supports
`gpu_memory_utilization` and `tensor_parallel_size`; llama.cpp supports GPU layer,
parallel, and tensor-split controls. A multi-GPU placement is not automatically
better: it consumes both lanes and is used only for models/profiles that need it.

The optional resource manager can coordinate these runtimes with Creative Studio,
but it is OFF by default. Static slot configuration continues to work while it is
off.

## Optional companion services

Standalone TGW, SillyTavern, and OpenClaw are not inference backends for slot
selection. They appear in Operations only when detected as installed. Systemd
configuration is separately required before lifecycle buttons are enabled.

## Other viable servers

SGLang, TensorRT-LLM, and raw Transformers could become future catalog backends,
but they are not currently integrated and therefore must not appear in routing or
dashboard choices. A new backend requires authoritative format/task metadata,
launcher, readiness parser, served identity verification, availability probe,
clean-host assets, and integration tests before it is selectable.

## Filesystem layout

The default root is `/srv/2bananas/engines`:

```text
models/                         one directory per model
chat_active_model -> models/X   stable slot alias
intent_active_model -> models/Y
small_active_model -> models/Z
embed_active_model -> models/E
.llm-manager-staging/           incomplete managed work
.llm-manager-components/        immutable managed component versions
llama.cpp-src -> ...             stable component link
vllm-env -> ...
text-generation-webui -> ...
tabbyapi-src -> ...
SillyTavern -> ...
openclaw -> ...
```

See [Engine layout runbook](guides/RB-ENGINES-LAYOUT.md) for migration and
ownership checks.
