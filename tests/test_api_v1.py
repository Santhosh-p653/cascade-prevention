import pytest
from httpx import ASGITransport, AsyncClient

from backend.main import app, reset_state


@pytest.fixture(autouse=True)
def clean_state():
    reset_state()
    yield
    reset_state()


@pytest.mark.asyncio
async def test_service_registry_crud_and_rfc7807_errors():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Default order-service exists
        list_resp = await client.get("/api/v1/services")
        assert list_resp.status_code == 200
        names = [s["service_name"] for s in list_resp.json()]
        assert "order-service" in names

        # Register a new service
        create_resp = await client.post(
            "/api/v1/services",
            json={
                "service_name": "billing-api",
                "base_url": "http://billing:8000",
                "latency_threshold_ms": 200.0,
                "cpu_threshold_pct": 80.0,
                "memory_threshold_pct": 85.0,
                "min_replicas": 1,
                "max_replicas": 5,
                "current_replicas": 1,
            },
        )
        assert create_resp.status_code == 201
        assert create_resp.json()["service_name"] == "billing-api"

        # Duplicate registration returns RFC 7807 problem+json
        dup_resp = await client.post(
            "/api/v1/services",
            json={"service_name": "billing-api", "base_url": "http://billing:8000"},
        )
        assert dup_resp.status_code == 409
        assert dup_resp.headers["content-type"].startswith("application/problem+json")
        problem = dup_resp.json()
        assert problem["status"] == 409
        assert "title" in problem
        assert "detail" in problem

        # Missing service returns RFC 7807 404
        missing_resp = await client.get("/api/v1/services/unknown-svc")
        assert missing_resp.status_code == 404
        assert missing_resp.headers["content-type"].startswith("application/problem+json")

        # Update and delete
        patch_resp = await client.patch(
            "/api/v1/services/billing-api",
            json={"current_replicas": 2, "cpu_threshold_pct": 75.0},
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["current_replicas"] == 2

        del_resp = await client.delete("/api/v1/services/billing-api")
        assert del_resp.status_code == 204


@pytest.mark.asyncio
async def test_heartbeat_updates_status_and_detects_resource_incidents():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        await client.post(
            "/api/v1/services",
            json={
                "service_name": "catalog-api",
                "base_url": "http://catalog:8000",
                "cpu_threshold_pct": 80.0,
                "memory_threshold_pct": 85.0,
            },
        )

        hb_resp = await client.post(
            "/api/v1/services/catalog-api/heartbeat",
            json={
                "status": "degraded",
                "cpu_pct": 92.5,
                "memory_pct": 88.0,
                "active_connections": 140,
                "rps": 320.0,
                "queue_depth": 45,
            },
        )
        assert hb_resp.status_code == 200
        body = hb_resp.json()
        assert body["service"]["status"] == "degraded"
        assert body["latest_resources"]["cpu_pct"] == 92.5
        assert len(body["new_incidents"]) >= 2

        inc_resp = await client.get("/api/v1/incidents?service=catalog-api")
        assert inc_resp.status_code == 200
        reasons = [inc["reason"] for inc in inc_resp.json()]
        assert any("CPU" in r for r in reasons)
        assert any("Memory" in r for r in reasons)


@pytest.mark.asyncio
async def test_v1_simulate_high_traffic_and_resource_modes():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        await client.post(
            "/api/v1/services",
            json={
                "service_name": "checkout-svc",
                "base_url": "simulated://checkout-svc",
                "latency_threshold_ms": 300.0,
                "cpu_threshold_pct": 80.0,
                "memory_threshold_pct": 85.0,
            },
        )

        # Simulate traffic_spike
        spike_resp = await client.post("/api/v1/services/checkout-svc/simulate?mode=traffic_spike")
        assert spike_resp.status_code == 200
        spike_data = spike_resp.json()
        assert spike_data["service_name"] == "checkout-svc"
        assert spike_data["resources"]["rps"] >= 100.0
        assert spike_data["resources"]["cpu_pct"] > 80.0

        # Simulate memory_leak
        mem_resp = await client.post("/api/v1/services/checkout-svc/simulate?mode=memory_leak")
        assert mem_resp.status_code == 200
        assert mem_resp.json()["resources"]["memory_pct"] > 85.0

        # Per-service metrics endpoint
        metrics_resp = await client.get("/api/v1/services/checkout-svc/metrics")
        assert metrics_resp.status_code == 200
        metrics = metrics_resp.json()
        assert metrics["total_requests"] == 2
        assert metrics["latest_resources"]["memory_pct"] > 85.0

        # Circuit breakers overview
        breakers_resp = await client.get("/api/v1/circuit-breakers")
        assert breakers_resp.status_code == 200
        assert "checkout-svc" in breakers_resp.json()


@pytest.mark.asyncio
async def test_legacy_endpoints_remain_compatible():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        health = await client.get("/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        sim_ok = await client.post("/simulate?mode=healthy")
        assert sim_ok.status_code == 200
        assert sim_ok.json()["status_code"] == 200
        assert sim_ok.json()["circuit_state"] == "CLOSED"

        sim_slow = await client.post("/simulate?mode=slow")
        assert sim_slow.status_code == 200

        metrics = await client.get("/metrics")
        assert metrics.status_code == 200
        assert metrics.json()["total_requests"] == 2

        incidents = await client.get("/incidents")
        assert incidents.status_code == 200
        assert len(incidents.json()) >= 1
        inc_id = incidents.json()[0]["incident_id"]

        diag = await client.post(f"/diagnostics/{inc_id}")
        assert diag.status_code == 200
        assert diag.json()["incident_id"] == inc_id

        cb = await client.get("/circuit-breaker")
        assert cb.status_code == 200
        assert cb.json()["state"] == "CLOSED"

        missing_diag = await client.post("/diagnostics/INC-DOES-NOT-EXIST")
        assert missing_diag.status_code == 404
        assert missing_diag.headers["content-type"].startswith("application/problem+json")


@pytest.mark.asyncio
async def test_telemetry_ingestion_and_circuit_breaker_trip_via_v1():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        await client.post(
            "/api/v1/services",
            json={
                "service_name": "edge-api",
                "base_url": "http://edge:8080",
                "latency_threshold_ms": 150.0,
                "error_threshold_count": 2,
            },
        )

        # Ingest slow + error telemetry from sidecar/SDK
        t1 = await client.post(
            "/api/v1/services/edge-api/telemetry",
            json={
                "endpoint": "/checkout",
                "status_code": 502,
                "duration_ms": 210.0,
            },
        )
        assert t1.status_code == 200
        body1 = t1.json()
        assert body1["service"]["status"] == "unhealthy"
        assert len(body1["new_incidents"]) == 1

        t2 = await client.post(
            "/api/v1/services/edge-api/telemetry",
            json={
                "endpoint": "/checkout",
                "status_code": 503,
                "duration_ms": 50.0,
                "cpu_pct": 85.0,
                "memory_pct": 60.0,
            },
        )
        assert t2.status_code == 200
        reasons = [inc["reason"] for inc in t2.json()["new_incidents"]]
        assert any("cascade" in r.lower() for r in reasons)
        assert any("cpu" in r.lower() for r in reasons)

        # Verify simulator error mode trips per-service breaker after 2 errors
        for _ in range(2):
            resp = await client.post("/api/v1/services/edge-api/simulate?mode=error")
            assert resp.status_code == 200
        # 3rd call hits OPEN circuit fallback
        open_resp = await client.post("/api/v1/services/edge-api/simulate?mode=error")
        assert open_resp.status_code == 200
        assert open_resp.json()["circuit_state"] == "OPEN"
        assert open_resp.json()["data"]["circuit_open"] is True
