from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


def validate_replica_bounds(min_replicas: int, max_replicas: int, current_replicas: int) -> None:
    """Validate that replica bounds are consistent."""
    if min_replicas > max_replicas:
        raise ValueError("min_replicas must be less than or equal to max_replicas")
    if current_replicas < min_replicas or current_replicas > max_replicas:
        raise ValueError("current_replicas must be between min_replicas and max_replicas")


class ServiceHealthStatus(StrEnum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNHEALTHY = "unhealthy"
    UNKNOWN = "unknown"


class ScalingPolicy(StrEnum):
    DRY_RUN = "dry_run"
    AUTO_SCALE = "auto_scale"


class ServiceBase(BaseModel):
    """Shared configuration attributes for a monitored service."""

    service_name: str = Field(..., min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    base_url: str = Field(..., min_length=1)
    health_endpoint: str = Field(default="/health")
    latency_threshold_ms: float = Field(default=300.0, gt=0)
    error_threshold_count: int = Field(default=3, ge=1)
    cpu_threshold_pct: float = Field(default=80.0, gt=0, le=100.0)
    memory_threshold_pct: float = Field(default=85.0, gt=0, le=100.0)
    queue_threshold: int = Field(default=20, ge=1)
    min_replicas: int = Field(default=1, ge=1)
    max_replicas: int = Field(default=5, ge=1)
    current_replicas: int = Field(default=1, ge=1)
    cpu_limit_millicores: int = Field(default=500, ge=50)
    memory_limit_mb: int = Field(default=512, ge=64)
    scaling_policy: ScalingPolicy = Field(default=ScalingPolicy.DRY_RUN)

    @model_validator(mode="after")
    def _check_replicas(self) -> "ServiceBase":
        validate_replica_bounds(self.min_replicas, self.max_replicas, self.current_replicas)
        return self


class ServiceCreate(ServiceBase):
    """DTO for registering a new monitored service."""


class ServiceUpdate(BaseModel):
    """DTO for partially updating service thresholds or capacity limits."""

    base_url: str | None = None
    health_endpoint: str | None = None
    latency_threshold_ms: float | None = Field(default=None, gt=0)
    error_threshold_count: int | None = Field(default=None, ge=1)
    cpu_threshold_pct: float | None = Field(default=None, gt=0, le=100.0)
    memory_threshold_pct: float | None = Field(default=None, gt=0, le=100.0)
    queue_threshold: int | None = Field(default=None, ge=1)
    min_replicas: int | None = Field(default=None, ge=1)
    max_replicas: int | None = Field(default=None, ge=1)
    current_replicas: int | None = Field(default=None, ge=1)
    cpu_limit_millicores: int | None = Field(default=None, ge=50)
    memory_limit_mb: int | None = Field(default=None, ge=64)
    scaling_policy: ScalingPolicy | None = None


class ServiceResponse(ServiceBase):
    """DTO returned for registered service state."""

    model_config = ConfigDict(from_attributes=True)

    status: ServiceHealthStatus = ServiceHealthStatus.UNKNOWN
    last_heartbeat_at: float | None = None
    circuit_state: str | None = None


class ResourceSnapshot(BaseModel):
    """Point-in-time resource and load telemetry for a service."""

    service_name: str
    cpu_pct: float = Field(..., ge=0.0, le=100.0)
    memory_pct: float = Field(..., ge=0.0, le=100.0)
    active_connections: int = Field(default=0, ge=0)
    rps: float = Field(default=0.0, ge=0.0)
    queue_depth: int = Field(default=0, ge=0)
    timestamp: float


class HeartbeatRequest(BaseModel):
    """Payload submitted by a plugin sidecar or service probe."""

    status: ServiceHealthStatus = ServiceHealthStatus.HEALTHY
    cpu_pct: float = Field(..., ge=0.0, le=100.0)
    memory_pct: float = Field(..., ge=0.0, le=100.0)
    active_connections: int = Field(default=0, ge=0)
    rps: float = Field(default=0.0, ge=0.0)
    queue_depth: int = Field(default=0, ge=0)


class HeartbeatResponse(BaseModel):
    """Response returned after ingesting a service heartbeat."""

    service: ServiceResponse
    latest_resources: ResourceSnapshot
    new_incidents: list[dict[str, Any]]


class TelemetryIngestRequest(BaseModel):
    """Request telemetry payload forwarded by a sidecar proxy or SDK middleware."""

    endpoint: str = Field(..., min_length=1)
    status_code: int = Field(..., ge=100, le=599)
    duration_ms: float = Field(..., ge=0.0)
    cpu_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    memory_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    active_connections: int | None = Field(default=None, ge=0)
    rps: float | None = Field(default=None, ge=0.0)
    queue_depth: int | None = Field(default=None, ge=0)


class TelemetryIngestResponse(BaseModel):
    """Response returned after ingesting request telemetry from a plugin."""

    service: ServiceResponse
    circuit_state: str
    new_incidents: list[dict[str, Any]]


class ScalingExecuteRequest(BaseModel):
    """Request payload to dry-run or execute a scaling decision."""

    service_name: str = Field(..., min_length=1, max_length=64)
    strategy: str = Field(..., min_length=1)
    target_replicas: int = Field(..., ge=1)
    cpu_millicores: int = Field(..., ge=50)
    memory_mb: int = Field(..., ge=64)
    incident_id: str | None = None
    approve: bool = Field(default=False)


class ProblemDetails(BaseModel):
    """RFC 7807 Problem Details schema for API errors."""

    type: str = "about:blank"
    title: str
    status: int
    detail: str
    instance: str | None = None
