"""
model_inspector.py — Detect model format, loader, and recommended TGW flags.

Supports: EXL2, EXL3, GGUF, AWQ, GPTQ, FP16/BF16/FP8 safetensors, LoRA adapters.
"""

import json
import os
import pathlib
import re
import struct
import subprocess
from typing import Optional

MODELS_DIR = os.getenv(
    "SERVER_MODELS_DIR",
    os.getenv("MODELS_DIR", "/srv/2bananas/engines/models"),
)

# ---------------------------------------------------------------------------
# Chat-template heuristics (from model name)
# ---------------------------------------------------------------------------
CHAT_TEMPLATE_GUESS = [
    (re.compile(r"(?i)qwen"),              "chatml"),
    (re.compile(r"(?i)llama[-_\s]?3"),     "llama-3"),
    (re.compile(r"(?i)llama"),             "llama"),
    (re.compile(r"(?i)mistral|mixtral"),   "mistral"),
    (re.compile(r"(?i)phi[-_\s]?[34]|phi"),"phi"),
    (re.compile(r"(?i)gemma"),             "gemma"),
    (re.compile(r"(?i)hermes"),            "chatml"),
]

# ---------------------------------------------------------------------------
# Format detection helpers
# ---------------------------------------------------------------------------

def _has_extension(model_path: pathlib.Path, ext: str) -> bool:
    """Check if any file with given extension exists (non-recursive for speed)."""
    return any(p.suffix.lower() == ext for p in model_path.iterdir() if p.is_file())


def _has_deep_extension(model_path: pathlib.Path, ext: str) -> bool:
    """Recursive check for extension."""
    return any(p.suffix.lower() == ext for p in model_path.rglob("*") if p.is_file())


def _read_json(path: pathlib.Path) -> Optional[dict]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


_GGUF_FIXED_VALUE_SIZES = {
    0: 1,   # uint8
    1: 1,   # int8
    2: 2,   # uint16
    3: 2,   # int16
    4: 4,   # uint32
    5: 4,   # int32
    6: 4,   # float32
    7: 1,   # bool
    10: 8,  # uint64
    11: 8,  # int64
    12: 8,  # float64
}


def _gguf_read_exact(handle, size: int) -> bytes:
    data = handle.read(size)
    if len(data) != size:
        raise EOFError("truncated GGUF metadata")
    return data


def _gguf_read_string(handle) -> str:
    length = struct.unpack("<Q", _gguf_read_exact(handle, 8))[0]
    if length > 16 * 1024 * 1024:
        raise ValueError("GGUF metadata string is unreasonably large")
    return _gguf_read_exact(handle, length).decode("utf-8", errors="replace")


def _gguf_skip_value(handle, value_type: int, count: int = 1) -> None:
    fixed_size = _GGUF_FIXED_VALUE_SIZES.get(value_type)
    if fixed_size is not None:
        handle.seek(fixed_size * count, os.SEEK_CUR)
        return
    if value_type == 8:  # string
        for _ in range(count):
            length = struct.unpack("<Q", _gguf_read_exact(handle, 8))[0]
            handle.seek(length, os.SEEK_CUR)
        return
    if value_type == 9:  # array
        element_type = struct.unpack("<I", _gguf_read_exact(handle, 4))[0]
        element_count = struct.unpack("<Q", _gguf_read_exact(handle, 8))[0]
        _gguf_skip_value(handle, element_type, element_count)
        return
    raise ValueError(f"unsupported GGUF metadata value type: {value_type}")


def _gguf_read_integer(handle, value_type: int) -> int | None:
    formats = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 10: "<Q", 11: "<q"}
    fmt = formats.get(value_type)
    if fmt is None:
        _gguf_skip_value(handle, value_type)
        return None
    return int(struct.unpack(fmt, _gguf_read_exact(handle, struct.calcsize(fmt)))[0])


def _gguf_context_length(model_path: pathlib.Path) -> int | None:
    """Read the advertised context from a GGUF header without loading tensor data."""
    candidates = sorted(path for path in model_path.iterdir() if path.is_file() and path.suffix.lower() == ".gguf")
    if len(candidates) != 1:
        return None
    try:
        with candidates[0].open("rb") as handle:
            if _gguf_read_exact(handle, 4) != b"GGUF":
                return None
            version = struct.unpack("<I", _gguf_read_exact(handle, 4))[0]
            if version not in {2, 3}:
                return None
            _gguf_read_exact(handle, 8)  # tensor count
            metadata_count = struct.unpack("<Q", _gguf_read_exact(handle, 8))[0]
            if metadata_count > 100_000:
                return None
            for _ in range(metadata_count):
                key = _gguf_read_string(handle)
                value_type = struct.unpack("<I", _gguf_read_exact(handle, 4))[0]
                if key.endswith(".context_length"):
                    value = _gguf_read_integer(handle, value_type)
                    return value if value and value > 0 else None
                _gguf_skip_value(handle, value_type)
    except (OSError, EOFError, ValueError, struct.error):
        return None
    return None


def detect_native_context_length(model_path: pathlib.Path, kind: str) -> int | None:
    if kind == "gguf":
        return _gguf_context_length(model_path)

    config = _read_json(model_path / "config.json") or {}
    text_config = config.get("text_config", {}) if isinstance(config.get("text_config"), dict) else {}
    for source in (text_config, config):
        for key in ("max_position_embeddings", "max_seq_len", "max_sequence_length", "model_max_length"):
            try:
                value = int(source.get(key, 0) or 0)
            except (TypeError, ValueError):
                continue
            if value > 0:
                return value
    return None


def recommended_context_length(model_name: str, model_path: pathlib.Path, kind: str, native: int | None) -> int:
    sidecar = _read_json(model_path / "llm-manager.json") or {}
    llama_section = sidecar.get("llamacpp", {}) if isinstance(sidecar.get("llamacpp"), dict) else {}
    raw_override = sidecar.get("recommended_context_length", llama_section.get("recommended_context_length"))
    try:
        override = int(raw_override or 0)
    except (TypeError, ValueError):
        override = 0
    if override > 0:
        return override
    if str(model_name).strip().lower() == "cydonia-24b-v4zg-q4_k_m".lower():
        return 32768
    if native and native > 0:
        return min(int(native), 32768)
    return 8192


def resolve_lora_base_path(model_path: pathlib.Path, models_dir: pathlib.Path | None = None) -> pathlib.Path | None:
    """Resolve a PEFT adapter's base checkpoint within the managed model root."""
    adapter = _read_json(model_path / "adapter_config.json") or {}
    raw = str(adapter.get("base_model_name_or_path") or "").strip()
    if not raw:
        return None
    root = (models_dir or pathlib.Path(MODELS_DIR)).resolve()
    reference = pathlib.Path(raw).expanduser()
    candidates = [reference] if reference.is_absolute() else [
        root / raw,
        root / raw.replace("/", "__"),
        root / reference.name,
    ]
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except Exception:
            continue
        if resolved != root and not resolved.is_relative_to(root):
            continue
        if resolved.is_dir() and (resolved / "config.json").is_file():
            return resolved
    return None


def detect_kind(model_path: pathlib.Path) -> str:
    """
    Detect the model format/kind.  Returns one of:
    exl2, exl3, gguf, awq, gptq, transformers, multimodal, lora, unknown
    """
    name_lower = model_path.name.lower()

    # --- EXL2 / EXL3 (file extension is definitive) ---
    if _has_extension(model_path, ".exl2") or _has_deep_extension(model_path, ".exl2"):
        return "exl2"
    if _has_extension(model_path, ".exl3") or _has_deep_extension(model_path, ".exl3"):
        return "exl3"

    # --- GGUF ---
    if _has_extension(model_path, ".gguf"):
        return "gguf"

    # --- LoRA adapter ---
    if (model_path / "adapter_config.json").exists():
        return "lora"

    # --- Check config.json for quant method / modality ---
    config = _read_json(model_path / "config.json")
    if config:
        qc = config.get("quantization_config", {})
        quant_method = qc.get("quant_method", "").lower()
        # Quantization format is authoritative for serving compatibility. Some
        # EXL3 checkpoints also contain a vision tower; both ExLlamaV3-backed
        # runtimes can load those models, so they must not fall into the generic
        # unsupported multimodal lane.
        if quant_method in {"exl2", "exllamav2"}:
            return "exl2"
        if quant_method in {"exl3", "exllamav3"}:
            return "exl3"
        if quant_method == "awq":
            return "awq"
        if quant_method in ("gptq", "auto-gptq"):
            return "gptq"

        # Other vision-capable checkpoints are currently treated as
        # multimodal lanes until a compatible local backend is registered.
        if any(
            key in config
            for key in ("vision_config", "image_token_id", "video_token_id", "vision_start_token_id", "vision_end_token_id")
        ):
            return "multimodal"

    # --- Name-based hints ---
    if re.search(r"(?i)[-_]awq", name_lower):
        return "awq"
    if re.search(r"(?i)[-_]gptq", name_lower):
        return "gptq"
    if re.search(r"(?i)[-_]exl2", name_lower):
        return "exl2"
    if re.search(r"(?i)[-_]exl3", name_lower):
        return "exl3"
    if re.search(r"(?i)\.gguf", name_lower):
        return "gguf"

    # --- Standard transformers (safetensors or bin) ---
    if (model_path / "config.json").exists():
        return "transformers"

    return "unknown"


def detect_loader(kind: str) -> Optional[str]:
    """Map a model kind to a current text-generation-webui loader.

    ``None`` means that TGW is not a supported standalone serving lane for
    the format.  EXL2 is intentionally TabbyAPI-only in this deployment:
    current TGW releases no longer expose the ExLlamaV2 loader.
    """
    return {
        "exl2":         None,
        "exl3":         "ExLlamav3",
        "gguf":         "llama.cpp",
        "awq":          None,
        "gptq":         None,
        "transformers": "Transformers",
        "multimodal":   None,
        "lora":         None,
        "unknown":      None,
    }.get(kind)


def detect_capabilities(model_path: pathlib.Path, kind: str) -> list[str]:
    """Derive serving capabilities from checkpoint metadata, never from a model name alone."""
    config = _read_json(model_path / "config.json") or {}
    declared = config.get("llm_manager_capabilities")
    allowed = {
        "chat",
        "completions",
        "embeddings",
        "classification",
        "structured_output",
        "tool_calling",
        "reasoning",
        "vision",
    }
    if isinstance(declared, list):
        normalized = {str(value).strip().lower() for value in declared if str(value).strip()}
        return sorted(normalized & allowed)

    raw_architectures = config.get("architectures", []) if isinstance(config.get("architectures"), list) else []
    architectures = {
        str(value).strip().lower()
        for value in raw_architectures
        if str(value).strip()
    }
    if any("sequenceclassification" in architecture for architecture in architectures):
        return ["classification"]
    if (
        (model_path / "modules.json").exists()
        or (model_path / "sentence_bert_config.json").exists()
        or any("embedding" in architecture or "sentence" in architecture for architecture in architectures)
        or any(architecture.endswith(("bertmodel", "robertamodel", "xlmrobertamodel")) for architecture in architectures)
    ):
        return ["embeddings"]
    # A PEFT adapter is loadable only when its base checkpoint resolves within
    # the managed model root. vLLM then owns the combined serving lifecycle.
    if kind == "lora":
        return ["chat", "completions"] if resolve_lora_base_path(model_path) is not None else []
    if kind in {"exl2", "exl3", "gguf", "awq", "gptq", "transformers"}:
        capabilities = ["chat", "completions"]
        if kind in {"exl2", "exl3"} and any(
            key in config
            for key in ("vision_config", "image_token_id", "video_token_id", "vision_start_token_id", "vision_end_token_id")
        ):
            capabilities.append("vision")
        return capabilities
    return []


def recommend_backends(kind: str) -> tuple[str, list[str]]:
    """
    Return (recommended_backend, fallback_backends) for a detected model kind.

    Backends are intentionally coarse for Phase 1:
    - tgw: text-generation-webui compatibility lane
    - vllm: throughput-oriented HF/AWQ/GPTQ lane
    - tabbyapi: ExLlama lane for EXL2/EXL3
    """
    mapping = {
        "exl2": ("tabbyapi", []),
        "exl3": ("tabbyapi", ["tgw"]),
        "awq": ("vllm", []),
        "gptq": ("vllm", []),
        "gguf": ("llamacpp", ["tgw"]),
        "transformers": ("vllm", ["tgw"]),
        "multimodal": ("unsupported", []),
        "lora": ("vllm", []),
        "unknown": ("unsupported", []),
    }
    return mapping.get(kind, ("tgw", []))


def detect_dtype(model_path: pathlib.Path, kind: str) -> Optional[str]:
    """Try to determine dtype from config or filename."""
    config = _read_json(model_path / "config.json")
    if config:
        dtype = config.get("torch_dtype")
        if dtype:
            return dtype

    name = model_path.name.lower()
    if "fp16" in name:
        return "float16"
    if "bf16" in name:
        return "bfloat16"
    if "fp8" in name:
        return "float8_e4m3fn"
    if "fp32" in name:
        return "float32"
    return None


def detect_bpw(model_path: pathlib.Path) -> Optional[float]:
    """Try to extract bits-per-weight from name or measurement.json."""
    name = model_path.name
    # e.g. "4.0bpw", "6.5bpw", "6_5"
    m = re.search(r"(\d+)[._](\d+)\s*bpw", name, re.I)
    if m:
        return float(f"{m.group(1)}.{m.group(2)}")
    m = re.search(r"(\d+)\s*bpw", name, re.I)
    if m:
        return float(m.group(1))

    # Check measurement.json (exllamav2 output)
    meas = _read_json(model_path / "measurement.json")
    if meas and "bits" in meas:
        return float(meas["bits"])

    return None


def guess_chat_template(model_name: str, model_path: pathlib.Path) -> tuple[str, Optional[str]]:
    """
    Returns (mode, raw_template).
    mode is one of: "tokenizer", "chatml", "llama-3", "llama", "mistral", "phi", "gemma", "auto"
    raw_template is the Jinja2 template string if found in tokenizer_config.json.
    """
    tok_cfg = model_path / "tokenizer_config.json"
    if tok_cfg.exists():
        data = _read_json(tok_cfg)
        if data:
            tpl = data.get("chat_template")
            if isinstance(tpl, str) and tpl.strip():
                return "tokenizer", tpl

    for rx, tpl_name in CHAT_TEMPLATE_GUESS:
        if rx.search(model_name):
            return tpl_name, None

    return "auto", None


def estimate_vram_mb(model_path: pathlib.Path, kind: str, bpw: Optional[float]) -> Optional[int]:
    """Rough VRAM estimate for the model weights only (no KV cache)."""
    config = _read_json(model_path / "config.json")
    if not config:
        return None

    # Try to compute from parameter count
    num_params = config.get("num_parameters")
    if not num_params:
        # Estimate from architecture
        hidden = config.get("hidden_size", 0)
        layers = config.get("num_hidden_layers", 0)
        vocab = config.get("vocab_size", 0)
        if hidden and layers:
            # Rough: params ≈ 12 * layers * hidden^2 + vocab * hidden * 2
            num_params = 12 * layers * hidden * hidden + vocab * hidden * 2

    if not num_params:
        return None

    if bpw:
        bits = bpw
    elif kind in ("exl2", "exl3"):
        bits = 4.5  # reasonable default
    elif kind == "gguf":
        bits = 4.0
    elif kind in ("awq", "gptq"):
        bits = 4.0
    else:
        dtype = detect_dtype(model_path, kind)
        bits = {"float16": 16, "bfloat16": 16, "float32": 32, "float8_e4m3fn": 8}.get(dtype or "", 16)

    return int(num_params * bits / 8 / 1048576)


# ---------------------------------------------------------------------------
# Main inspect function
# ---------------------------------------------------------------------------

def inspect_one(model_name: str, base_dir: str | pathlib.Path | None = None) -> dict:
    """Full inspection of a single model directory."""
    base = pathlib.Path(base_dir or MODELS_DIR).resolve()
    requested = pathlib.Path(str(model_name))
    model_path = requested.resolve() if requested.is_absolute() else (base / requested).resolve()
    try:
        model_path.relative_to(base)
    except ValueError:
        model_path = base / "__invalid_model_path__"
    exists = model_path.exists() and model_path.is_dir()

    if not exists:
        return {
            "exists": False,
            "model_name": model_name,
            "path": str(model_path),
            "kind": "unknown",
            "capabilities": [],
            "loader": None,
            "recommended_backend": "tgw",
            "fallback_backends": [],
            "unsupported_reason": None,
            "bpw": None,
            "dtype": None,
            "chat_template_mode": "auto",
            "chat_template_raw": None,
            "native_context_length": None,
            "recommended_context_length": 8192,
            "vram_estimate_mb": None,
            "tgw_args": [],
        }

    kind = detect_kind(model_path)
    capabilities = detect_capabilities(model_path, kind)
    loader = detect_loader(kind)
    recommended_backend, fallback_backends = recommend_backends(kind)
    if capabilities and not {"chat", "completions"}.intersection(capabilities):
        recommended_backend, fallback_backends = "vllm", []
    unsupported_reason = None
    if kind == "multimodal":
        unsupported_reason = (
            "Multimodal checkpoints are not currently supported by local backends "
            "(tgw, vllm, tabbyapi) in this deployment."
        )
    lora_base_path = resolve_lora_base_path(model_path) if kind == "lora" else None
    if kind == "lora" and lora_base_path is None:
        recommended_backend = "unsupported"
        fallback_backends = []
        unsupported_reason = (
            "The adapter's base model (base_model_name_or_path) does not resolve to a checkpoint "
            "inside the managed models directory."
        )
    elif kind == "unknown":
        unsupported_reason = "The model format could not be identified from checkpoint metadata."
    bpw = detect_bpw(model_path)
    dtype = detect_dtype(model_path, kind)
    tpl_mode, tpl_raw = guess_chat_template(model_name, model_path)
    vram = estimate_vram_mb(model_path, kind, bpw)
    native_context = detect_native_context_length(model_path, kind)
    recommended_context = recommended_context_length(model_name, model_path, kind, native_context)

    # Build recommended TGW args
    tgw_args = []
    if loader:
        tgw_args = [
            "--extensions", "openai",
            "--nowebui",
            "--listen", "--listen-host", "127.0.0.1",
            "--model-dir", str(base),
            "--model", model_name,
            "--loader", loader,
        ]

    if tgw_args and tpl_mode and tpl_mode != "auto":
        tgw_args += ["--chat-template", tpl_mode if tpl_mode != "tokenizer" else "auto"]

    return {
        "exists": True,
        "model_name": model_name,
        "path": str(model_path),
        "kind": kind,
        "capabilities": capabilities,
        "loader": loader,
        "recommended_backend": recommended_backend,
        "fallback_backends": fallback_backends,
        "unsupported_reason": unsupported_reason,
        "base_model": lora_base_path.name if lora_base_path else None,
        "base_model_path": str(lora_base_path) if lora_base_path else None,
        "bpw": bpw,
        "dtype": dtype,
        "chat_template_mode": tpl_mode,
        "chat_template_raw": tpl_raw,
        "native_context_length": native_context,
        "recommended_context_length": recommended_context,
        "vram_estimate_mb": vram,
        "tgw_args": tgw_args,
    }


def inspect_batch(names: list[str]) -> dict:
    """Inspect multiple models at once."""
    return {name: inspect_one(name) for name in names}


def get_gpu_info() -> list[dict]:
    """Query nvidia-smi for GPU name, total/used/free VRAM."""
    try:
        r = subprocess.run(
            ["nvidia-smi",
             "--query-gpu=index,name,memory.total,memory.used,memory.free,utilization.gpu",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10,
        )
        if r.returncode != 0:
            return []
        gpus = []
        for line in r.stdout.strip().splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 6:
                gpus.append({
                    "index": int(parts[0]),
                    "name": parts[1],
                    "vram_total_mb": int(parts[2]),
                    "vram_used_mb": int(parts[3]),
                    "vram_free_mb": int(parts[4]),
                    "gpu_util_pct": int(parts[5]),
                })
        return gpus
    except Exception:
        return []
