import time

from backend.schemas import (
    ServiceCreate,
    ServiceHealthStatus,
    ServiceResponse,
    ServiceUpdate,
    validate_replica_bounds,
)


class DuplicateServiceError(Exception):
    """Raised when attempting to register a service name that already exists."""


class ServiceNotFoundError(Exception):
    """Raised when a requested service does not exist in the registry."""


class InvalidServiceConfigError(ValueError):
    """Raised when updating a service produces invalid threshold or replica bounds."""


class ServiceRegistry:
    """In-memory repository of monitored services and their thresholds/capacity bounds."""

    def __init__(self, seed_defaults: bool = True) -> None:
        self._services: dict[str, ServiceResponse] = {}
        if seed_defaults:
            self._seed_default_services()

    def _seed_default_services(self) -> None:
        self.create(
            ServiceCreate(
                service_name="order-service",
                base_url="simulated://order-service",
                health_endpoint="/health",
                latency_threshold_ms=300.0,
                error_threshold_count=3,
                cpu_threshold_pct=80.0,
                memory_threshold_pct=85.0,
                queue_threshold=20,
                min_replicas=1,
                max_replicas=5,
                current_replicas=1,
                cpu_limit_millicores=500,
                memory_limit_mb=512,
            )
        )

    def create(self, payload: ServiceCreate) -> ServiceResponse:
        if payload.service_name in self._services:
            raise DuplicateServiceError(f"Service '{payload.service_name}' is already registered")
        record = ServiceResponse(**payload.model_dump())
        self._services[payload.service_name] = record
        return record

    def get(self, service_name: str) -> ServiceResponse:
        service = self._services.get(service_name)
        if not service:
            raise ServiceNotFoundError(f"Service '{service_name}' was not found")
        return service

    def list_all(self) -> list[ServiceResponse]:
        return list(self._services.values())

    def update(self, service_name: str, payload: ServiceUpdate) -> ServiceResponse:
        existing = self.get(service_name)
        updates = payload.model_dump(exclude_unset=True)
        updated = existing.model_copy(update=updates)
        try:
            validate_replica_bounds(
                updated.min_replicas,
                updated.max_replicas,
                updated.current_replicas,
            )
        except ValueError as exc:
            raise InvalidServiceConfigError(str(exc)) from exc
        self._services[service_name] = updated
        return updated

    def update_status(
        self,
        service_name: str,
        status: ServiceHealthStatus,
        heartbeat_at: float | None = None,
    ) -> ServiceResponse:
        existing = self.get(service_name)
        updated = existing.model_copy(
            update={
                "status": status,
                "last_heartbeat_at": heartbeat_at if heartbeat_at is not None else time.time(),
            }
        )
        self._services[service_name] = updated
        return updated

    def delete(self, service_name: str) -> None:
        if service_name not in self._services:
            raise ServiceNotFoundError(f"Service '{service_name}' was not found")
        del self._services[service_name]

    def clear(self, seed_defaults: bool = True) -> None:
        self._services.clear()
        if seed_defaults:
            self._seed_default_services()
