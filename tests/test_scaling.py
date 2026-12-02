import pytest
from httpx import ASGITransport, AsyncClient

from backend.main import app, reset_state
from backend.scaling.adapter import (
    DockerScalingAdapter,
    ScalingRequest,
    SimulatorScalingAdapter,
)
from backend.schemas import ScalingPolicy
from backend.services import control_plane


@pytest.fixture(autouse=True)
def clean_state():
    reset_state()
    yield
    reset_state()


@pytest.mark.asyncio
async def test_simulator_scaling_adapter_dry_run_and_apply():
    adapter = SimulatorScalingAdapter(control_plane.registry)
    dry_res = await adapter.apply_scaling(
        ScalingRequest(
            service_name="order-service",
            strategy="horizontal",
            target_replicas=3,
            cpu_millicores=500,
            memory_mb=512,
            dry_run=True,
        )
    )
    assert dry_res.dry_run is True
    assert dry_res.applied is False
    assert control_plane.get_service("order-service").current_replicas == 1

    live_res = await adapter.apply_scaling(
        ScalingRequest(
            service_name="order-service",
            strategy="horizontal",
            target_replicas=3,
            cpu_millicores=500,
            memory_mb=512,
            dry_run=False,
        )
    )
    assert live_res.applied is True
    assert control_plane.get_service("order-service").current_replicas == 3


@pytest.mark.asyncio
async def test_docker_scaling_adapter_with_mocked_client():
    class FakeDockerClient:
        def __init__(self) -> None:
            self.calls: list[dict] = []

        async def scale_service(
            self,
            service_name: str,
            replicas: int,
            cpu_millicores: int,
            memory_mb: int,
        ) -> None:
            self.calls.append(
                {
                    "service_name": service_name,
                    "replicas": replicas,
                    "cpu_millicores": cpu_millicores,
                    "memory_mb": memory_mb,
                }
            )

    docker_client = FakeDockerClient()
    adapter = DockerScalingAdapter(control_plane.registry, docker_client=docker_client)

    dry = await adapter.apply_scaling(
        ScalingRequest(
            service_name="order-service",
            strategy="vertical",
            target_replicas=1,
            cpu_millicores=1000,
            memory_mb=1024,
            dry_run=True,
        )
    )
    assert dry.applied is False
    assert len(docker_client.calls) == 0

    applied = await adapter.apply_scaling(
        ScalingRequest(
            service_name="order-service",
            strategy="vertical",
            target_replicas=1,
            cpu_millicores=1000,
            memory_mb=1024,
            dry_run=False,
        )
    )
    assert applied.applied is True
    assert applied.adapter == "docker"
    assert len(docker_client.calls) == 1
    assert docker_client.calls[0]["memory_mb"] == 1024


@pytest.mark.asyncio
async def test_scaling_execution_policy_audit_and_recovery_via_api():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Simulate traffic_spike -> high CPU (92%)
        spike_before = await client.post(
            "/api/v1/services/order-service/simulate?mode=traffic_spike"
        )
        assert spike_before.status_code == 200
        assert spike_before.json()["resources"]["cpu_pct"] > 80.0

        # Default policy is dry_run -> without approve=true, it runs as dry_run
        dry_exec = await client.post(
            "/api/v1/scaling/execute",
            json={
                "service_name": "order-service",
                "strategy": "horizontal",
                "target_replicas": 3,
                "cpu_millicores": 500,
                "memory_mb": 512,
                "approve": False,
            },
        )
        assert dry_exec.status_code == 200
        assert dry_exec.json()["dry_run"] is True
        assert dry_exec.json()["applied"] is False

        # Approve & apply scaling
        apply_exec = await client.post(
            "/api/v1/scaling/execute",
            json={
                "service_name": "order-service",
                "strategy": "horizontal",
                "target_replicas": 3,
                "cpu_millicores": 500,
                "memory_mb": 512,
                "approve": True,
            },
        )
        assert apply_exec.status_code == 200
        assert apply_exec.json()["applied"] is True
        assert apply_exec.json()["target_replicas"] == 3

        # Re-simulate traffic_spike -> CPU drops below threshold after scaling!
        spike_after = await client.post(
            "/api/v1/services/order-service/simulate?mode=traffic_spike"
        )
        assert spike_after.status_code == 200
        assert spike_after.json()["resources"]["cpu_pct"] < 50.0

        # Audit log recorded both dry-run and applied actions
        audit_resp = await client.get("/api/v1/scaling/audit?service=order-service")
        assert audit_resp.status_code == 200
        assert len(audit_resp.json()) == 2

        # Register auto_scale service and verify approve=False still auto-applies
        await client.post(
            "/api/v1/services",
            json={
                "service_name": "auto-svc",
                "base_url": "simulated://auto-svc",
                "scaling_policy": ScalingPolicy.AUTO_SCALE.value,
            },
        )
        auto_exec = await client.post(
            "/api/v1/scaling/execute",
            json={
                "service_name": "auto-svc",
                "strategy": "horizontal",
                "target_replicas": 2,
                "cpu_millicores": 500,
                "memory_mb": 512,
                "approve": False,
            },
        )
        assert auto_exec.status_code == 200
        assert auto_exec.json()["applied"] is True
        assert auto_exec.json()["dry_run"] is False

        # Cooldown blocks immediate second scaling on auto-svc
        cooldown_exec = await client.post(
            "/api/v1/scaling/execute",
            json={
                "service_name": "auto-svc",
                "strategy": "horizontal",
                "target_replicas": 4,
                "cpu_millicores": 500,
                "memory_mb": 512,
                "approve": True,
            },
        )
        assert cooldown_exec.status_code == 409
        assert cooldown_exec.headers["content-type"].startswith("application/problem+json")

        # Historical incident similarity endpoint
        await client.post("/api/v1/services/order-service/simulate?mode=memory_leak")
        incidents = (await client.get("/api/v1/incidents?service=order-service")).json()
        assert len(incidents) >= 2
        similar_resp = await client.get(f"/api/v1/incidents/{incidents[0]['incident_id']}/similar")
        assert similar_resp.status_code == 200
        assert len(similar_resp.json()) >= 1
