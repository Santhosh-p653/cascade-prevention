import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Query, status
from fastapi.responses import StreamingResponse

from backend.monitoring import Incident
from backend.scaling.adapter import ScalingExecutionResult
from backend.schemas import (
    HeartbeatRequest,
    HeartbeatResponse,
    ScalingExecuteRequest,
    ServiceCreate,
    ServiceResponse,
    ServiceUpdate,
    TelemetryIngestRequest,
    TelemetryIngestResponse,
)
from backend.services import control_plane

router = APIRouter(prefix="/api/v1", tags=["v1"])

SIM_MODE_PATTERN = (
    "^(healthy|slow|timeout|error|traffic_spike|cpu_saturation|memory_leak|downstream_down)$"
)


@router.post("/services", response_model=ServiceResponse, status_code=status.HTTP_201_CREATED)
def register_service(payload: ServiceCreate) -> ServiceResponse:
    return control_plane.register_service(payload)


@router.get("/services", response_model=list[ServiceResponse])
def list_services() -> list[ServiceResponse]:
    return control_plane.list_services()


@router.get("/services/{service_name}", response_model=ServiceResponse)
def get_service(service_name: str) -> ServiceResponse:
    return control_plane.get_service(service_name)


@router.patch("/services/{service_name}", response_model=ServiceResponse)
def update_service(service_name: str, payload: ServiceUpdate) -> ServiceResponse:
    return control_plane.update_service(service_name, payload)


@router.delete("/services/{service_name}", status_code=status.HTTP_204_NO_CONTENT)
def delete_service(service_name: str) -> None:
    control_plane.delete_service(service_name)


@router.post("/services/{service_name}/heartbeat", response_model=HeartbeatResponse)
def service_heartbeat(service_name: str, payload: HeartbeatRequest) -> HeartbeatResponse:
    return control_plane.ingest_heartbeat(service_name, payload)


@router.post("/services/{service_name}/telemetry", response_model=TelemetryIngestResponse)
def ingest_service_telemetry(
    service_name: str,
    payload: TelemetryIngestRequest,
) -> TelemetryIngestResponse:
    return control_plane.ingest_telemetry(service_name, payload)


@router.post("/services/{service_name}/simulate")
async def simulate_service(
    service_name: str,
    mode: str = Query("healthy", pattern=SIM_MODE_PATTERN),
) -> dict[str, Any]:
    return await control_plane.simulate_service(service_name=service_name, mode=mode)


@router.get("/services/{service_name}/metrics")
def get_service_metrics(service_name: str) -> dict[str, Any]:
    return control_plane.get_metrics(service_name=service_name)


@router.get("/incidents", response_model=list[Incident])
def get_incidents(service: str | None = Query(None)) -> list[Incident]:
    return control_plane.get_incidents(service_name=service)


@router.get("/circuit-breakers")
def get_circuit_breakers() -> dict[str, dict[str, Any]]:
    return control_plane.get_all_circuits()


@router.post("/diagnostics/{incident_id}")
def generate_diagnosis(incident_id: str) -> dict[str, Any]:
    return control_plane.diagnose_incident(incident_id)


@router.get("/agent/stream/{incident_id}")
async def stream_agent_reasoning(incident_id: str) -> StreamingResponse:
    control_plane.get_incident(incident_id)

    async def _event_stream() -> AsyncIterator[str]:
        async for event in control_plane.agent_workflow.stream(incident_id):
            event_name = "plan" if event.get("stage") == "emit_plan" else "step"
            yield f"event: {event_name}\ndata: {json.dumps(event)}\n\n"

    return StreamingResponse(_event_stream(), media_type="text/event-stream")


@router.get("/incidents/{incident_id}/similar")
def get_similar_incidents(
    incident_id: str,
    limit: int = Query(5, ge=1, le=20),
) -> list[dict[str, Any]]:
    return control_plane.find_similar_incidents(incident_id, limit=limit)


@router.post("/scaling/execute", response_model=ScalingExecutionResult)
async def execute_scaling(payload: ScalingExecuteRequest) -> ScalingExecutionResult:
    return await control_plane.execute_scaling(payload)


@router.get("/scaling/audit")
def list_scaling_audit(service: str | None = Query(None)) -> list[dict[str, Any]]:
    return control_plane.get_scaling_audits(service_name=service)
