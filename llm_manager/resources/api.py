from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from .broker import ResourceBroker, ResourceManagerDisabled
from .registry import RegistryError
from .schemas import (
    BenchmarkSessionCreate,
    DeviceStateUpdate,
    HeartbeatRequest,
    LeaseAction,
    MeasurementCreate,
    ProfilePromotionRequest,
    ProfileUpsert,
    ResourceControlUpdate,
    ResourceRequestCreate,
    RuntimeRegistration,
)
from .store import ResourceConflict, ResourceNotFound


def build_resource_router(provider: Callable[[], ResourceBroker]) -> APIRouter:
    router = APIRouter(prefix="/resources", tags=["resources"])

    def call(action: Callable[[ResourceBroker], Any]) -> Any:
        try:
            return action(provider())
        except ResourceNotFound as exc:
            raise HTTPException(404, f"resource object not found: {exc.args[0]}") from exc
        except ResourceConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except ResourceManagerDisabled as exc:
            raise HTTPException(
                503,
                {
                    "code": "RESOURCE_MANAGER_DISABLED",
                    "message": str(exc),
                    "action": exc.action,
                    "retryable": False,
                },
            ) from exc
        except RegistryError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.get("/status")
    def status():
        return call(lambda broker: broker.summary())

    @router.get("/control")
    def control():
        return call(lambda broker: broker.control_status())

    @router.put("/control")
    def update_control(payload: ResourceControlUpdate):
        return call(
            lambda broker: broker.set_control(
                payload.enabled,
                expected_version=payload.expected_version,
                actor=payload.actor,
                reason=payload.reason,
            )
        )

    @router.get("/registry")
    def registry():
        return call(lambda broker: broker.registry.public_document())

    @router.get("/topology")
    def topology(refresh: bool = False):
        return call(lambda broker: broker.topology(refresh=refresh))

    @router.post("/discover")
    def discover():
        return call(lambda broker: broker.discover_runtimes())

    @router.post("/reconcile")
    def reconcile():
        return call(lambda broker: broker.reconcile())

    @router.post("/scheduler/tick")
    def scheduler_tick():
        return call(lambda broker: broker.tick())

    @router.get("/requests")
    def list_requests(
        state: list[str] | None = Query(default=None),
        limit: int = Query(default=200, ge=1, le=2000),
    ):
        return call(lambda broker: {"requests": broker.store.list_requests(states=state, limit=limit)})

    @router.post("/requests", status_code=202)
    def create_request(payload: ResourceRequestCreate):
        return call(lambda broker: broker.create_request(payload))

    @router.get("/requests/{request_id}")
    def get_request(request_id: str):
        return call(lambda broker: broker.store.get_request(request_id))

    @router.post("/requests/{request_id}/plan")
    def plan_request(request_id: str):
        return call(lambda broker: broker.schedule_request(request_id, dry_run=True))

    @router.post("/requests/{request_id}/cancel")
    def cancel_request(request_id: str):
        return call(lambda broker: broker.cancel(request_id))

    @router.post("/requests/{request_id}/heartbeat")
    def heartbeat(request_id: str, payload: HeartbeatRequest):
        return call(lambda broker: broker.heartbeat(request_id, payload))

    @router.post("/requests/{request_id}/resume")
    def resume(request_id: str, payload: LeaseAction):
        return call(lambda broker: broker.resume(request_id, payload))

    @router.post("/requests/{request_id}/reclaim-quarantined")
    def reclaim_quarantined(request_id: str, payload: LeaseAction):
        return call(lambda broker: broker.reclaim_quarantined(request_id, payload))

    @router.post("/requests/{request_id}/complete")
    def complete(request_id: str, payload: LeaseAction):
        return call(lambda broker: broker.finish(request_id, payload, "completed"))

    @router.post("/requests/{request_id}/fail")
    def fail(request_id: str, payload: LeaseAction):
        return call(lambda broker: broker.finish(request_id, payload, "failed"))

    @router.post("/requests/{request_id}/release-canceled")
    def release_canceled(request_id: str, payload: LeaseAction):
        return call(lambda broker: broker.finish(request_id, payload, "canceled"))

    @router.get("/allocations")
    def allocations(active_only: bool = False):
        return call(lambda broker: {"allocations": broker.store.list_allocations(active_only=active_only)})

    @router.get("/events")
    def events(
        request_id: str | None = None,
        limit: int = Query(default=200, ge=1, le=2000),
    ):
        return call(lambda broker: {"events": broker.store.list_events(request_id=request_id, limit=limit)})

    @router.get("/profiles")
    def profiles(workload_id: str | None = None):
        return call(lambda broker: {"profiles": broker.store.list_profiles(workload_id=workload_id)})

    @router.post("/profiles")
    def upsert_profile(payload: ProfileUpsert):
        return call(lambda broker: broker.upsert_profile(payload))

    @router.post("/profiles/benchmarks", status_code=202)
    def create_benchmark(payload: BenchmarkSessionCreate):
        return call(lambda broker: broker.create_benchmark_session(payload))

    @router.get("/profiles/{profile_id}/measurements")
    def measurements(profile_id: str, limit: int = Query(default=200, ge=1, le=2000)):
        return call(
            lambda broker: {
                "profile": broker.store.get_profile(profile_id),
                "measurements": broker.store.list_measurements(profile_id, limit=limit),
            }
        )

    @router.post("/profiles/{profile_id}/measurements")
    def add_measurement(profile_id: str, payload: MeasurementCreate):
        return call(lambda broker: broker.add_measurement(profile_id, payload))

    @router.post("/profiles/{profile_id}/promote-controlled")
    def promote_controlled(profile_id: str, payload: ProfilePromotionRequest):
        return call(
            lambda broker: broker.store.promote_controlled_measurements(
                profile_id,
                minimum_samples=payload.minimum_samples,
                safety_margin=payload.safety_margin,
            )
        )

    @router.get("/runtimes")
    def runtimes():
        return call(lambda broker: {"runtimes": broker.runtime_views()})

    @router.post("/runtimes/{runtime_id}/unload")
    def unload_runtime(runtime_id: str):
        return call(lambda broker: broker.unload_runtime(runtime_id))

    @router.post("/runtimes")
    def register_runtime(payload: RuntimeRegistration):
        return call(lambda broker: broker.register_runtime(payload))

    @router.post("/runtimes/{runtime_id}/pin")
    def pin_runtime(runtime_id: str):
        return call(lambda broker: broker.runtime_pin(runtime_id, True))

    @router.post("/runtimes/{runtime_id}/unpin")
    def unpin_runtime(runtime_id: str):
        return call(lambda broker: broker.runtime_pin(runtime_id, False))

    @router.post("/devices/{device_id}/state")
    def device_state(device_id: str, payload: DeviceStateUpdate):
        return call(lambda broker: broker.store.set_device_state(device_id, payload.state))

    return router
