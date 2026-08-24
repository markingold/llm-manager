#!/usr/bin/env python3
"""Create a non-MTP GGUF from a Qwen GGUF with bundled NextN tensors.

The input is never modified. The output is written through a partial file and
published only after the GGUF writer closes successfully.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import gguf


def _field_value(reader: gguf.GGUFReader, key: str):
    field = reader.get_field(key)
    return field.contents() if field is not None else None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()

    source = args.input.resolve()
    output = args.output.resolve()
    partial = output.with_name(f".{output.name}.partial")
    if not source.is_file():
        raise SystemExit(f"input GGUF not found: {source}")
    if output.exists() or partial.exists():
        raise SystemExit(f"refusing to overwrite existing output: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)

    reader = gguf.GGUFReader(source, "r")
    arch = str(_field_value(reader, gguf.Keys.General.ARCHITECTURE) or "")
    if arch != "qwen35":
        raise SystemExit(f"expected qwen35 architecture, found: {arch or 'missing'}")

    block_key = f"{arch}.block_count"
    nextn_key = f"{arch}.nextn_predict_layers"
    block_count = int(_field_value(reader, block_key) or 0)
    nextn_layers = int(_field_value(reader, nextn_key) or 0)
    if block_count < 2 or nextn_layers < 1 or nextn_layers >= block_count:
        raise SystemExit(
            f"invalid MTP metadata: block_count={block_count}, nextn_predict_layers={nextn_layers}"
        )

    main_block_count = block_count - nextn_layers
    dropped_prefixes = tuple(f"blk.{index}." for index in range(main_block_count, block_count))
    kept = [tensor for tensor in reader.tensors if not tensor.name.startswith(dropped_prefixes)]
    dropped = [tensor for tensor in reader.tensors if tensor.name.startswith(dropped_prefixes)]
    if not dropped or len(kept) + len(dropped) != len(reader.tensors):
        raise SystemExit("could not identify the bundled MTP tensors")

    writer = gguf.GGUFWriter(partial, arch=arch, endianess=reader.endianess)
    alignment = _field_value(reader, gguf.Keys.General.ALIGNMENT)
    if alignment is not None:
        writer.data_alignment = int(alignment)

    for field in reader.fields.values():
        if field.name == gguf.Keys.General.ARCHITECTURE or field.name.startswith("GGUF."):
            continue
        value = field.contents()
        value_type = field.types[0]
        sub_type = field.types[-1] if value_type == gguf.GGUFValueType.ARRAY else None
        if field.name == block_key:
            value = main_block_count
        elif field.name == nextn_key:
            value = 0
        if value is not None:
            writer.add_key_value(field.name, value, value_type, sub_type=sub_type)

    for tensor in kept:
        writer.add_tensor(
            tensor.name,
            tensor.data,
            raw_shape=tensor.data.shape,
            raw_dtype=tensor.tensor_type,
            tensor_endianess=reader.endianess,
        )

    writer.open_output_file(partial)
    writer.write_header_to_file()
    writer.write_kv_data_to_file()
    writer.write_tensors_to_file(progress=True)
    writer.close()
    os.replace(partial, output)
    print(
        f"wrote {output} with {len(kept)} tensors; removed {len(dropped)} MTP tensors; "
        f"block_count={main_block_count}"
    )


if __name__ == "__main__":
    main()
