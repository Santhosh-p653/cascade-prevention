import logging
import os
from typing import Any

import httpx
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class PluginConfig(BaseModel):
    """Configuration for the Cascade Prevention SDK middleware or sidecar proxy."""

    service_name: str = Field(..., min_length=1, max_length=64)
    control_plane_url: str = Field(default="http://localhost:8000")
    base_url: str = Field(default="http://localhost:8001")
    health_endpoint: str = Field(default="/health")
    latency_threshold_ms: float = Field(default=300.0, gt=0)
    error_threshold_count: int = Field(default=3, ge=1)
    cpu_threshold_pct: float = Field(default=80.0, gt=0, le=100.0)
    memory_threshold_pct: float = Field(default=85.0, gt=0, le=100.0)
    request_timeout_ms: float = Field(default=2000.0, gt=0)
    recovery_cooldown_seconds: float = Field(default=5.0, gt=0)
    fallback_status_code: int = Field(default=503, ge=200, le=599)
    fallback_message: str = Field(
        default="Cached/degraded fallback response (Circuit Breaker active)"
    )
    auto_register: bool = Field(default=True)

    @classmethod
    def from_env(cls, service_name: str | None = None) -> "PluginConfig":
        """Build PluginConfig from environment variables."""
        return cls(
            service_name=service_name or os.getenv("SERVICE_NAME") or "wrapped-service",
            control_plane_url=os.getenv("CONTROL_PLANE_URL", "http://localhost:8000"),
            base_url=os.getenv("SERVICE_BASE_URL", "http://localhost:8001"),
            health_endpoint=os.getenv("HEALTH_ENDPOINT", "/health"),
            latency_threshold_ms=float(os.getenv("LATENCY_THRESHOLD_MS", "300.0")),
            error_threshold_count=int(os.getenv("ERROR_THRESHOLD_COUNT", "3")),
            cpu_threshold_pct=float(os.getenv("CPU_THRESHOLD_PCT", "80.0")),
            memory_threshold_pct=float(os.getenv("MEMORY_THRESHOLD_PCT", "85.0")),
            request_timeout_ms=float(os.getenv("REQUEST_TIMEOUT_MS", "2000.0")),
            recovery_cooldown_seconds=float(os.getenv("RECOVERY_COOLDOWN_SECONDS", "5.0")),
            fallback_status_code=int(os.getenv("FALLBACK_STATUS_CODE", "503")),
            fallback_message=os.getenv(
                "FALLBACK_MESSAGE",
                "Cached/degraded fallback response (Circuit Breaker active)",
            ),
            auto_register=os.getenv("AUTO_REGISTER", "true").lower() in ("1", "true", "yes"),
        )


class ControlPlaneClient:
    """Async HTTP client for registering services and forwarding telemetry to the Control Plane."""

    def __init__(
        self,
        base_url: str,
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 2.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            base_url=self.base_url,
            timeout=timeout_seconds,
        )

    async def register_service(self, config: PluginConfig) -> bool:
        """Register the wrapped service with the Control Plane (idempotent on 409)."""
        payload = {
            "service_name": config.service_name,
            "base_url": config.base_url,
            "health_endpoint": config.health_endpoint,
            "latency_threshold_ms": config.latency_threshold_ms,
            "error_threshold_count": config.error_threshold_count,
            "cpu_threshold_pct": config.cpu_threshold_pct,
            "memory_threshold_pct": config.memory_threshold_pct,
        }
        try:
            resp = await self._client.post(f"{self.base_url}/api/v1/services", json=payload)
        except httpx.HTTPError as exc:
            logger.warning("Failed to register service '%s': %s", config.service_name, exc)
            return False
        else:
            return resp.status_code in (200, 201, 409)

    async def send_heartbeat(
        self,
        service_name: str,
        status: str,
        cpu_pct: float,
        memory_pct: float,
        active_connections: int = 0,
        rps: float = 0.0,
        queue_depth: int = 0,
    ) -> dict[str, Any] | None:
        """Submit an active health + resource heartbeat to the Control Plane."""
        payload = {
            "status": status,
            "cpu_pct": cpu_pct,
            "memory_pct": memory_pct,
            "active_connections": active_connections,
            "rps": rps,
            "queue_depth": queue_depth,
        }
        try:
            resp = await self._client.post(
                f"{self.base_url}/api/v1/services/{service_name}/heartbeat",
                json=payload,
            )
            if resp.status_code < 300:
                return resp.json()
        except httpx.HTTPError as exc:
            logger.warning("Heartbeat delivery failed for '%s': %s", service_name, exc)
        return None

    async def forward_telemetry(
        self,
        service_name: str,
        endpoint: str,
        status_code: int,
        duration_ms: float,
        cpu_pct: float | None = None,
        memory_pct: float | None = None,
        active_connections: int | None = None,
        rps: float | None = None,
    ) -> dict[str, Any] | None:
        """Forward request latency/status telemetry to the Control Plane."""
        payload: dict[str, Any] = {
            "endpoint": endpoint,
            "status_code": status_code,
            "duration_ms": round(duration_ms, 2),
        }
        if cpu_pct is not None:
            payload["cpu_pct"] = cpu_pct
        if memory_pct is not None:
            payload["memory_pct"] = memory_pct
        if active_connections is not None:
            payload["active_connections"] = active_connections
        if rps is not None:
            payload["rps"] = rps

        try:
            resp = await self._client.post(
                f"{self.base_url}/api/v1/services/{service_name}/telemetry",
                json=payload,
            )
            if resp.status_code < 300:
                return resp.json()
        except httpx.HTTPError as exc:
            logger.warning("Telemetry forwarding failed for '%s': %s", service_name, exc)
        return None

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
