import asyncio

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient

from backend.main import app as control_plane_app
from backend.main import reset_state
from sdk.client import ControlPlaneClient, PluginConfig
from sdk.middleware import CascadeResilienceMiddleware


@pytest.fixture(autouse=True)
def clean_control_plane():
    reset_state()
    yield
    reset_state()


@pytest.mark.asyncio
async def test_control_plane_client_registers_heartbeats_and_forwards_telemetry():
    cp_http = AsyncClient(
        transport=ASGITransport(app=control_plane_app),
        base_url="http://control-plane",
    )
    client = ControlPlaneClient(base_url="http://control-plane", http_client=cp_http)
    config = PluginConfig(
        service_name="sdk-orders",
        control_plane_url="http://control-plane",
        base_url="http://sdk-orders:8001",
        latency_threshold_ms=200.0,
        error_threshold_count=2,
    )

    assert await client.register_service(config) is True
    # Idempotent on duplicate registration (409)
    assert await client.register_service(config) is True

    hb = await client.send_heartbeat(
        service_name="sdk-orders",
        status="healthy",
        cpu_pct=32.5,
        memory_pct=48.0,
        active_connections=4,
        rps=12.0,
        queue_depth=0,
    )
    assert hb is not None
    assert hb["service"]["status"] == "healthy"

    tel = await client.forward_telemetry(
        service_name="sdk-orders",
        endpoint="/orders",
        status_code=200,
        duration_ms=42.0,
    )
    assert tel is not None
    assert tel["service"]["service_name"] == "sdk-orders"

    await cp_http.aclose()


@pytest.mark.asyncio
async def test_plugin_config_from_env_and_unreachable_control_plane(monkeypatch):
    import httpx

    monkeypatch.setenv("SERVICE_NAME", "env-service")
    monkeypatch.setenv("CONTROL_PLANE_URL", "http://cp:8000")
    monkeypatch.setenv("REQUEST_TIMEOUT_MS", "450")
    cfg = PluginConfig.from_env()
    assert cfg.service_name == "env-service"
    assert cfg.request_timeout_ms == 450.0

    def _fail_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    failing_http = AsyncClient(transport=httpx.MockTransport(_fail_handler), base_url="http://cp:8000")
    client = ControlPlaneClient(base_url="http://cp:8000", http_client=failing_http)
    assert await client.register_service(cfg) is False
    assert await client.send_heartbeat("env-service", "healthy", 10.0, 20.0) is None
    assert (
        await client.forward_telemetry(
            "env-service",
            "/ping",
            200,
            12.0,
            cpu_pct=10.0,
            memory_pct=20.0,
            active_connections=1,
            rps=5.0,
        )
        is None
    )
    await client.close()
    await failing_http.aclose()


@pytest.mark.asyncio
async def test_middleware_protects_app_and_forwards_telemetry():
    cp_http = AsyncClient(
        transport=ASGITransport(app=control_plane_app),
        base_url="http://control-plane",
    )
    cp_client = ControlPlaneClient(base_url="http://control-plane", http_client=cp_http)
    config = PluginConfig(
        service_name="wrapped-api",
        control_plane_url="http://control-plane",
        base_url="http://wrapped-api:8002",
        error_threshold_count=2,
        request_timeout_ms=80.0,
        recovery_cooldown_seconds=0.2,
    )
    await cp_client.register_service(config)

    demo_app = FastAPI()
    state = {"calls": 0}

    @demo_app.get("/health")
    async def health():
        return {"status": "ok"}

    @demo_app.get("/ok")
    async def ok():
        state["calls"] += 1
        return {"ok": True}

    @demo_app.get("/fail")
    async def fail():
        state["calls"] += 1
        return JSONResponse(status_code=503, content={"error": "upstream down"})

    @demo_app.get("/slow")
    async def slow():
        state["calls"] += 1
        await asyncio.sleep(0.2)
        return {"slow": True}

    middleware = CascadeResilienceMiddleware(
        demo_app,
        config=config,
        control_plane_client=cp_client,
    )

    async with AsyncClient(transport=ASGITransport(app=middleware), base_url="http://test") as c:
        # Health endpoint bypasses circuit breaker
        h = await c.get("/health")
        assert h.status_code == 200

        # Healthy call succeeds and forwards telemetry
        r_ok = await c.get("/ok")
        assert r_ok.status_code == 200
        await middleware.flush_telemetry()

        # Timeout triggers 504 (1st failure)
        r_slow = await c.get("/slow")
        assert r_slow.status_code == 504

        # 503 triggers 2nd failure and opens circuit
        r_fail = await c.get("/fail")
        assert r_fail.status_code == 503
        assert middleware.breaker.state.value == "OPEN"

        # Next call fast-fails with fallback without invoking downstream handler
        calls_before = state["calls"]
        r_open = await c.get("/ok")
        assert r_open.status_code == 503
        assert r_open.json()["circuit_open"] is True
        assert state["calls"] == calls_before

        await middleware.flush_telemetry()

        # Verify telemetry arrived in control plane
        metrics = await cp_http.get("/api/v1/services/wrapped-api/metrics")
        assert metrics.status_code == 200
        assert metrics.json()["total_requests"] >= 4

    await cp_http.aclose()
