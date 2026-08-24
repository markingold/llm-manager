from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class RequestState(str, Enum):
    SUBMITTED = "SUBMITTED"
    PLANNING = "PLANNING"
    WAITING = "WAITING"
    DRAINING = "DRAINING"
    PREPARING = "PREPARING"
    READY = "READY"
    RUNNING = "RUNNING"
    RELEASING = "RELEASING"
    RESTORING = "RESTORING"
    COMPLETED = "COMPLETED"
    CANCELED = "CANCELED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"
    EXPIRED = "EXPIRED"


TERMINAL_REQUEST_STATES = {
    RequestState.COMPLETED.value,
    RequestState.CANCELED.value,
    RequestState.REJECTED.value,
    RequestState.FAILED.value,
    RequestState.EXPIRED.value,
}

ACTIVE_ALLOCATION_STATES = {"RESERVED", "PREPARING", "READY", "RUNNING", "RELEASING", "QUARANTINED"}


class WorkloadRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=128, pattern=r"^[a-z0-9][a-z0-9._-]*$")
    revision: int = Field(default=1, ge=1, le=1_000_000)


class ResourceRequestCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    client_request_id: str = Field(min_length=1, max_length=256)
    source_job: dict[str, Any] = Field(default_factory=dict)
    workload: WorkloadRef
    shape: dict[str, Any] = Field(default_factory=dict)
    priority_class: str | None = Field(default=None, max_length=64)
    deadline_at: str | None = Field(default=None, max_length=64)

    @field_validator("client_request_id")
    @classmethod
    def _safe_request_id(cls, value: str) -> str:
        value = value.strip()
        if not value or any(ord(char) < 32 for char in value):
            raise ValueError("client_request_id contains control characters")
        return value

    @field_validator("source_job")
    @classmethod
    def _safe_source_job(cls, value: dict[str, Any]) -> dict[str, Any]:
        allowed = {"id", "kind", "project_id"}
        unknown = set(value) - allowed
        if unknown:
            raise ValueError(f"source_job contains unsupported keys: {', '.join(sorted(unknown))}")
        normalized = {str(key): str(item) for key, item in value.items()}
        if any(len(item) > 256 or any(ord(char) < 32 for char in item) for item in normalized.values()):
            raise ValueError("source_job values must be short printable identifiers")
        return normalized


class LeaseAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fencing_token: int = Field(ge=1)
    details: dict[str, Any] = Field(default_factory=dict)


class HeartbeatRequest(LeaseAction):
    progress: float | None = Field(default=None, ge=0, le=100)


class DeviceStateUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: str = Field(pattern=r"^(online|draining|maintenance|offline)$")
    reason: str = Field(default="operator request", max_length=500)


class ResourceControlUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    expected_version: int | None = Field(default=None, ge=1)
    actor: str = Field(default="dashboard", min_length=1, max_length=120)
    reason: str = Field(
        default="Operator changed resource manager state",
        min_length=1,
        max_length=500,
    )


class RuntimeRegistration(BaseModel):
    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    runtime_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._@-]*$")
    definition_id: str = Field(min_length=1, max_length=128)
    definition_revision: int = Field(default=1, ge=1)
    devices: list[str] = Field(default_factory=list, max_length=8)
    model_identity: str | None = Field(default=None, max_length=512)
    endpoint: str | None = Field(default=None, max_length=2048)
    unit_name: str | None = Field(default=None, max_length=256)
    observed_state: str = Field(default="unknown", max_length=32)
    desired_state: str = Field(default="stopped", max_length=32)
    accepting_work: bool = False
    pinned: bool = False
    preemptible: bool = False
    configuration_fingerprint: str | None = Field(default=None, max_length=256)


class ProfileUpsert(BaseModel):
    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    profile_id: str | None = Field(default=None, max_length=128)
    workload: WorkloadRef
    runtime_id: str = Field(min_length=1, max_length=128)
    model_identity: str = Field(default="", max_length=512)
    shape: dict[str, Any] = Field(default_factory=dict)
    device_count: int = Field(default=1, ge=1, le=8)
    exclusive_gpu: bool = True
    vram_peak_mib: int = Field(ge=0)
    ram_peak_mib: int = Field(ge=0)
    swap_peak_mib: int = Field(default=0, ge=0)
    load_seconds: float = Field(default=0, ge=0)
    release_seconds: float = Field(default=0, ge=0)
    safety_margin: float = Field(default=0.15, ge=0, le=2)
    sample_count: int = Field(default=0, ge=0)
    confidence: str = Field(default="conservative", pattern=r"^(conservative|measured|stale|unsafe)$")
    environment_fingerprint: str = Field(default="", max_length=256)


class MeasurementCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str = Field(default="production", pattern=r"^(controlled|production)$")
    shape: dict[str, Any] = Field(default_factory=dict)
    baseline: dict[str, Any] = Field(default_factory=dict)
    peak: dict[str, Any] = Field(default_factory=dict)
    steady: dict[str, Any] = Field(default_factory=dict)
    release: dict[str, Any] = Field(default_factory=dict)
    latency_seconds: float | None = Field(default=None, ge=0)
    throughput: float | None = Field(default=None, ge=0)
    outcome: str = Field(pattern=r"^(success|failed|oom|timeout|canceled)$")
    error_category: str | None = Field(default=None, max_length=128)
    telemetry_confidence: str = Field(default="partial", pattern=r"^(verified|partial|stale|conflict)$")


class ProfilePromotionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    minimum_samples: int = Field(default=3, ge=3, le=1000)
    safety_margin: float = Field(default=0.15, ge=0, le=2)


class BenchmarkSessionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_request_id: str = Field(min_length=1, max_length=256)
    workload: WorkloadRef
    shape: dict[str, Any] = Field(default_factory=dict)
    maximum_duration_seconds: int = Field(default=3600, ge=30, le=86400)
