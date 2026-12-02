import time
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from backend.api.v1.routes import SIM_MODE_PATTERN
from backend.api.v1.routes import router as v1_router
from backend.monitoring import Incident
from backend.registry import (
    DuplicateServiceError,
    InvalidServiceConfigError,
    ServiceNotFoundError,
)
from backend.schemas import ProblemDetails
from backend.services import control_plane

app = FastAPI(
    title="AI-Assisted DevOps Timeout Cascade Platform",
    version="1.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _problem_response(status_code: int, title: str, detail: str, request: Request) -> JSONResponse:
    payload = ProblemDetails(
        title=title,
        status=status_code,
        detail=detail,
        instance=str(request.url.path),
    )
    return JSONResponse(
        status_code=status_code,
        content=payload.model_dump(),
        media_type="application/problem+json",
    )


@app.exception_handler(DuplicateServiceError)
async def duplicate_service_handler(request: Request, exc: DuplicateServiceError) -> JSONResponse:
    return _problem_response(409, "Service Already Exists", str(exc), request)


@app.exception_handler(ServiceNotFoundError)
async def service_not_found_handler(request: Request, exc: ServiceNotFoundError) -> JSONResponse:
    return _problem_response(404, "Service Not Found", str(exc), request)


@app.exception_handler(InvalidServiceConfigError)
async def invalid_service_config_handler(
    request: Request,
    exc: InvalidServiceConfigError,
) -> JSONResponse:
    return _problem_response(422, "Invalid Service Configuration", str(exc), request)


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    return _problem_response(exc.status_code, "HTTP Error", str(exc.detail), request)


app.include_router(v1_router)


def reset_state() -> None:
    """Reset in-memory control plane state (used by automated tests)."""
    control_plane.reset()


@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "timestamp": time.time()}


@app.post("/simulate")
async def run_simulation(
    mode: str = Query("healthy", pattern=SIM_MODE_PATTERN),
    service: str = Query("order-service"),
) -> dict[str, Any]:
    return await control_plane.simulate_service(service_name=service, mode=mode)


@app.get("/metrics")
def get_metrics() -> dict[str, Any]:
    return control_plane.get_metrics()


@app.get("/incidents", response_model=list[Incident])
def get_incidents() -> list[Incident]:
    return control_plane.get_incidents()


@app.get("/circuit-breaker")
def get_circuit_state(service: str = Query("order-service")) -> dict[str, Any]:
    return control_plane.get_circuit_status(service_name=service)


@app.post("/diagnostics/{incident_id}")
def generate_diagnosis(incident_id: str) -> dict[str, Any]:
    return control_plane.diagnose_incident(incident_id)
