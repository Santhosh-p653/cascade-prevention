import pytest

from backend.registry import (
    DuplicateServiceError,
    ServiceNotFoundError,
    ServiceRegistry,
)
from backend.schemas import ServiceCreate, ServiceHealthStatus, ServiceUpdate


def test_registry_seeds_default_order_service():
    registry = ServiceRegistry()
    svc = registry.get("order-service")
    assert svc.service_name == "order-service"
    assert svc.min_replicas >= 1
    assert svc.current_replicas >= 1


def test_registry_create_list_update_delete():
    registry = ServiceRegistry()

    created = registry.create(
        ServiceCreate(
            service_name="payment-service",
            base_url="http://payment:8080",
            health_endpoint="/healthz",
            latency_threshold_ms=250.0,
            error_threshold_count=4,
            cpu_threshold_pct=75.0,
            memory_threshold_pct=80.0,
            min_replicas=1,
            max_replicas=6,
            current_replicas=2,
            cpu_limit_millicores=1000,
            memory_limit_mb=1024,
        )
    )
    assert created.service_name == "payment-service"
    assert created.current_replicas == 2
    assert created.status == ServiceHealthStatus.UNKNOWN

    services = registry.list_all()
    names = [s.service_name for s in services]
    assert "order-service" in names
    assert "payment-service" in names

    updated = registry.update(
        "payment-service",
        ServiceUpdate(cpu_threshold_pct=70.0, current_replicas=3),
    )
    assert updated.cpu_threshold_pct == 70.0
    assert updated.current_replicas == 3

    registry.update_status("payment-service", ServiceHealthStatus.DEGRADED)
    assert registry.get("payment-service").status == ServiceHealthStatus.DEGRADED

    registry.delete("payment-service")
    with pytest.raises(ServiceNotFoundError):
        registry.get("payment-service")


def test_registry_rejects_duplicate_and_missing_service():
    registry = ServiceRegistry()
    with pytest.raises(DuplicateServiceError):
        registry.create(ServiceCreate(service_name="order-service", base_url="http://localhost:8001"))

    with pytest.raises(ServiceNotFoundError):
        registry.get("nonexistent-service")

    with pytest.raises(ServiceNotFoundError):
        registry.delete("nonexistent-service")


def test_registry_validates_replica_bounds():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        ServiceCreate(
            service_name="bad-bounds",
            base_url="http://bad:8000",
            min_replicas=4,
            max_replicas=2,
            current_replicas=4,
        )

    with pytest.raises(ValidationError):
        ServiceCreate(
            service_name="bad-current",
            base_url="http://bad:8000",
            min_replicas=2,
            max_replicas=4,
            current_replicas=5,
        )

    registry = ServiceRegistry()
    with pytest.raises(ValueError):
        registry.update("order-service", ServiceUpdate(current_replicas=99))
