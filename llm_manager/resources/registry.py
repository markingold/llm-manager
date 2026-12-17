from __future__ import annotations

import json
import re
from copy import deepcopy
from pathlib import Path
from typing import Any

try:
    from jsonschema import Draft202012Validator
except ImportError:  # Ubuntu 22.04 system package exposes Draft 7 only.
    from jsonschema import Draft7Validator as Draft202012Validator


_SAFE_ID = re.compile(r"^[a-z0-9][a-z0-9._-]*$")

REGISTRY_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": ["schema_version", "devices", "runtimes", "instances", "workloads", "policy"],
    "properties": {
        "schema_version": {"const": 1},
        "devices": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "kind", "name", "total_memory_mib", "safety_reserve_mib"],
                "properties": {
                    "id": {"type": "string", "pattern": r"^[a-z0-9][a-z0-9:._-]*$"},
                    "kind": {"enum": ["cuda", "cpu"]},
                    "physical_index": {"type": ["integer", "null"], "minimum": 0},
                    "uuid": {"type": ["string", "null"], "maxLength": 128},
                    "pci_bus_id": {"type": ["string", "null"], "maxLength": 64},
                    "name": {"type": "string", "minLength": 1, "maxLength": 128},
                    "total_memory_mib": {"type": "integer", "minimum": 0},
                    "safety_reserve_mib": {"type": "integer", "minimum": 0},
                    "capabilities": {"type": "object"},
                },
            },
        },
        "runtimes": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "revision", "backend_type", "lifecycle", "supported_device_counts"],
                "properties": {
                    "id": {"type": "string", "pattern": r"^[a-z0-9][a-z0-9._-]*$"},
                    "revision": {"type": "integer", "minimum": 1},
                    "backend_type": {"type": "string", "minLength": 1},
                    "lifecycle": {"enum": ["observe", "http", "systemd"]},
                    "unit_allowlist": {"type": "array", "items": {"type": "string", "maxLength": 256}},
                    "endpoint_template": {"type": ["string", "null"], "maxLength": 2048},
                    "readiness_path": {"type": ["string", "null"], "maxLength": 256},
                    "unload_path": {"type": ["string", "null"], "maxLength": 256},
                    "supported_device_counts": {
                        "type": "array",
                        "minItems": 1,
                        "items": {"type": "integer", "minimum": 0, "maximum": 8},
                    },
                    "automatic_lifecycle": {"type": "boolean"},
                    "stop_after_unload": {"type": "boolean"},
                    "unload_settle_seconds": {"type": "number", "minimum": 0, "maximum": 60},
                },
            },
        },
        "instances": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "runtime_id", "devices", "endpoint", "unit_name", "desired_state"],
                "properties": {
                    "id": {"type": "string", "pattern": r"^[A-Za-z0-9][A-Za-z0-9._@-]*$"},
                    "runtime_id": {"type": "string", "pattern": r"^[a-z0-9][a-z0-9._-]*$"},
                    "devices": {
                        "type": "array",
                        "maxItems": 8,
                        "items": {"type": "string", "pattern": r"^[a-z0-9][a-z0-9:._-]*$"},
                    },
                    "endpoint": {"type": ["string", "null"], "maxLength": 2048},
                    "unit_name": {"type": ["string", "null"], "maxLength": 256},
                    "desired_state": {"enum": ["ready", "stopped", "on-demand"]},
                    "model_identity": {"type": ["string", "null"], "maxLength": 512},
                    "preemptible": {"type": "boolean"},
                },
            },
        },
        "workloads": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "id",
                    "revision",
                    "owner",
                    "kind",
                    "runtime_id",
                    "shape_schema",
                    "placement",
                    "priority_class",
                ],
                "properties": {
                    "id": {"type": "string", "pattern": r"^[a-z0-9][a-z0-9._-]*$"},
                    "revision": {"type": "integer", "minimum": 1},
                    "owner": {"type": "string", "minLength": 1, "maxLength": 128},
                    "kind": {"enum": ["llm", "embedding", "image", "video", "benchmark"]},
                    "runtime_id": {"type": "string", "pattern": r"^[a-z0-9][a-z0-9._-]*$"},
                    "shape_schema": {"type": "object"},
                    "placement": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["device_count", "exclusive_gpu"],
                        "properties": {
                            "device_count": {"type": "integer", "minimum": 0, "maximum": 8},
                            "exclusive_gpu": {"type": "boolean"},
                            "eligible_devices": {
                                "type": "array",
                                "items": {"type": "string", "pattern": r"^[a-z0-9][a-z0-9:._-]*$"},
                            },
                            "eligible_device_sets": {
                                "type": "array",
                                "items": {
                                    "type": "array",
                                    "minItems": 1,
                                    "maxItems": 8,
                                    "uniqueItems": True,
                                    "items": {"type": "string", "pattern": r"^[a-z0-9][a-z0-9:._-]*$"},
                                },
                            },
                            "runtime_instances": {
                                "type": "array",
                                "items": {"type": "string", "pattern": r"^[A-Za-z0-9][A-Za-z0-9._@-]*$"},
                            },
                            "minimum_available_ram_mib": {"type": "integer", "minimum": 0},
                        },
                    },
                    "priority_class": {"type": "string", "pattern": r"^[a-z0-9][a-z0-9._-]*$"},
                    "preemptible_when_idle": {"type": "boolean"},
                    "warm_ttl_seconds": {"type": "integer", "minimum": 0},
                },
            },
        },
        "policy": {
            "type": "object",
            "additionalProperties": False,
            "required": ["priority_classes", "lease_ttl_seconds", "host_ram_reserve_mib"],
            "properties": {
                "priority_classes": {
                    "type": "object",
                    "additionalProperties": {"type": "integer", "minimum": 0, "maximum": 10000},
                },
                "lease_ttl_seconds": {"type": "integer", "minimum": 15, "maximum": 86400},
                "recovery_grace_seconds": {"type": "integer", "minimum": 0, "maximum": 86400},
                "idle_grace_seconds": {"type": "integer", "minimum": 0, "maximum": 86400},
                "host_ram_reserve_mib": {"type": "integer", "minimum": 0},
                "automatic_lifecycle_enabled": {"type": "boolean"},
                "unknown_workloads_exclusive": {"type": "boolean"},
                "aging_interval_seconds": {"type": "integer", "minimum": 1, "maximum": 86400},
                "aging_max_bonus": {"type": "integer", "minimum": 0, "maximum": 10000},
                "maximum_pending_requests": {"type": "integer", "minimum": 1, "maximum": 100000},
                "maximum_pending_requests_per_client": {"type": "integer", "minimum": 1, "maximum": 100000},
            },
        },
    },
}


class RegistryError(ValueError):
    pass


class WorkloadRegistry:
    def __init__(self, document: dict[str, Any], source: Path | None = None):
        errors = sorted(Draft202012Validator(REGISTRY_SCHEMA).iter_errors(document), key=lambda row: list(row.path))
        if errors:
            detail = "; ".join(f"{'/'.join(map(str, row.path)) or '<root>'}: {row.message}" for row in errors[:10])
            raise RegistryError(f"invalid resource registry: {detail}")
        self.document = deepcopy(document)
        self.source = source
        self._runtimes = {str(row["id"]): row for row in document["runtimes"]}
        self._workloads = {(str(row["id"]), int(row["revision"])): row for row in document["workloads"]}
        self._devices = {str(row["id"]): row for row in document["devices"]}
        self._instances = {str(row["id"]): row for row in document["instances"]}
        for workload in document["workloads"]:
            runtime = self._runtimes.get(str(workload["runtime_id"]))
            if runtime is None:
                raise RegistryError(f"workload {workload['id']} references unknown runtime {workload['runtime_id']}")
            device_count = int(workload["placement"]["device_count"])
            if device_count not in {int(value) for value in runtime["supported_device_counts"]}:
                raise RegistryError(
                    f"workload {workload['id']} requires {device_count} devices but runtime {runtime['id']} does not support it"
                )
            for device_id in workload["placement"].get("eligible_devices", []):
                if device_id not in self._devices:
                    raise RegistryError(f"workload {workload['id']} references unknown device {device_id}")
            for device_set in workload["placement"].get("eligible_device_sets", []):
                for device_id in device_set:
                    if device_id not in self._devices:
                        raise RegistryError(f"workload {workload['id']} references unknown device {device_id}")
            for instance_id in workload["placement"].get("runtime_instances", []):
                if instance_id not in self._instances:
                    raise RegistryError(f"workload {workload['id']} references unknown runtime instance {instance_id}")
                if self._instances[instance_id]["runtime_id"] != workload["runtime_id"]:
                    raise RegistryError(f"workload {workload['id']} references an incompatible runtime instance {instance_id}")
        for instance in document["instances"]:
            runtime = self._runtimes.get(str(instance["runtime_id"]))
            if runtime is None:
                raise RegistryError(f"instance {instance['id']} references unknown runtime {instance['runtime_id']}")
            if len(instance["devices"]) not in {int(value) for value in runtime["supported_device_counts"]}:
                raise RegistryError(f"instance {instance['id']} has an unsupported device count")
            for device_id in instance["devices"]:
                if device_id not in self._devices:
                    raise RegistryError(f"instance {instance['id']} references unknown device {device_id}")
            unit = instance.get("unit_name")
            if unit and unit not in set(runtime.get("unit_allowlist", [])):
                raise RegistryError(f"instance {instance['id']} references non-allowlisted unit {unit}")

    @classmethod
    def load(cls, path: Path) -> "WorkloadRegistry":
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise RegistryError(f"resource registry is missing: {path}") from exc
        except (OSError, json.JSONDecodeError) as exc:
            raise RegistryError(f"resource registry cannot be read: {exc}") from exc
        if not isinstance(document, dict):
            raise RegistryError("resource registry root must be an object")
        return cls(document, source=path)

    def public_document(self) -> dict[str, Any]:
        return deepcopy(self.document)

    @property
    def policy(self) -> dict[str, Any]:
        return deepcopy(self.document["policy"])

    def devices(self) -> list[dict[str, Any]]:
        return deepcopy(list(self._devices.values()))

    def runtime(self, runtime_id: str) -> dict[str, Any]:
        row = self._runtimes.get(str(runtime_id))
        if row is None:
            raise RegistryError(f"unknown runtime: {runtime_id}")
        return deepcopy(row)

    def instances(self) -> list[dict[str, Any]]:
        return deepcopy(list(self._instances.values()))

    def workload(self, workload_id: str, revision: int) -> dict[str, Any]:
        row = self._workloads.get((str(workload_id), int(revision)))
        if row is None:
            raise RegistryError(f"unknown workload revision: {workload_id}@{revision}")
        return deepcopy(row)

    def validate_shape(self, workload: dict[str, Any], shape: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(shape, dict):
            raise RegistryError("workload shape must be an object")
        encoded = json.dumps(shape, sort_keys=True, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > 32768:
            raise RegistryError("workload shape exceeds 32 KiB")
        validator = Draft202012Validator(workload["shape_schema"])
        errors = sorted(validator.iter_errors(shape), key=lambda row: list(row.path))
        if errors:
            detail = "; ".join(f"{'/'.join(map(str, row.path)) or '<root>'}: {row.message}" for row in errors[:10])
            raise RegistryError(f"invalid workload shape: {detail}")
        return json.loads(encoded)

    def priority_value(self, name: str) -> int:
        priorities = self.document["policy"]["priority_classes"]
        if name not in priorities:
            raise RegistryError(f"unknown priority class: {name}")
        return int(priorities[name])


def shape_key(shape: dict[str, Any]) -> str:
    """Stable, bounded JSON identity for exact or explicitly bucketed shapes."""
    return json.dumps(shape, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
