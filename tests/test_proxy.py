import asyncio

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient

from backend.main import app as control_plane_app
from backend.main import reset_state
from proxy.app import create_proxy_app
from proxy.config import ProxySettings
from sdk.client import ControlPlaneClient


@pytest.fixture(autouse=True)
def clean_control_plane():
    reset_state()
    yield
    reset_state()


def _build_mock_upstream() -> tuple[FastAPI, dict]:
    upstream = FastAPI()
    state = {"healthy": True, "calls": 0, "mode": "ok"}

    @upstream.get("/health")
    async def health():
        if not state["healthy"]:
            return JSONResponse(status_code=503, content={"status": "unhealthy"})
        return {"status": "ok"}

    @upstream.get("/items")
    async def get_items(q: str = "all"):
        state["calls"] += 1
        if state["mode"] == "slow":
            await asyncio.sleep(0.2)
        if state["mode"] == "error":
            return JSONResponse(status_code=503, content={"error": "upstream broken"})
        return {"items": [q], "calls": state["calls"]}

    @upstream.post("/items")
    async def create_item(request: Request):
        state["calls"] += 1
        payload = await request.json()
        return {"created": payload}

    return upstream, state


@pytest.mark.asyncio
async def test_proxy_forwards_requests_breaks_circuit_and_recovers():
    upstream_app, upstream_state = _build_mock_upstream()
    upstream_http = AsyncClient(transport=ASGITransport(app=upstream_app), base_url="http://upstream")
    cp_http = AsyncClient(
        transport=ASGITransport(app=control_plane_app),
        base_url="http://control-plane",
    )
    cp_client = ControlPlaneClient(base_url="http://control-plane", http_client=cp_http)

    settings = ProxySettings(
        service_name="inventory-proxy-test",
        target_service_url="http://upstream",
        control_plane_url="http://control-plane",
        base_url="http://inventory-proxy:8080",
        request_timeout_ms=80.0,
        error_threshold_count=2,
        recovery_cooldown_seconds=0.15,
        health_probe_interval_seconds=60.0,
    )

    proxy_app = create_proxy_app(
        settings=settings,
        upstream_client=upstream_http,
        control_plane_client=cp_client,
    )

    async with proxy_app.router.lifespan_context(proxy_app):
        # Service auto-registered in control plane
        svc_resp = await cp_http.get("/api/v1/services/inventory-proxy-test")
        assert svc_resp.status_code == 200

        async with AsyncClient(
            transport=ASGITransport(app=proxy_app),
            base_url="http://proxy",
        ) as pc:
            # GET and POST proxying
            get_resp = await pc.get("/items?q=books")
            assert get_resp.status_code == 200
            assert get_resp.json()["items"] == ["books"]

            post_resp = await pc.post("/items", json={"sku": "ABC-1"})
            assert post_resp.status_code == 200
            assert post_resp.json()["created"] == {"sku": "ABC-1"}

            # Timeout enforcement (1st failure)
            upstream_state["mode"] = "slow"
            slow_resp = await pc.get("/items")
            assert slow_resp.status_code == 504

            # Upstream 503 error (2nd failure -> circuit opens)
            upstream_state["mode"] = "error"
            err_resp = await pc.get("/items")
            assert err_resp.status_code == 503

            status_resp = await pc.get("/_proxy/health")
            assert status_resp.status_code == 200
            assert status_resp.json()["circuit_state"] == "OPEN"

            # OPEN circuit returns fallback without hitting upstream
            calls_before = upstream_state["calls"]
            fb_resp = await pc.get("/items")
            assert fb_resp.status_code == 503
            assert fb_resp.headers.get("x-cascade-fallback") == "true"
            assert fb_resp.json()["circuit_open"] is True
            assert upstream_state["calls"] == calls_before

            # Wait for cooldown and recover
            upstream_state["mode"] = "ok"
            await asyncio.sleep(0.2)
            rec_resp = await pc.get("/items?q=recovered")
            assert rec_resp.status_code == 200
            assert rec_resp.json()["items"] == ["recovered"]

            # Active health probing -> healthy then unhealthy
            probe_ok = await pc.post("/_proxy/probe")
            assert probe_ok.status_code == 200
            assert probe_ok.json()["status"] == "healthy"

            upstream_state["healthy"] = False
            probe_bad = await pc.post("/_proxy/probe")
            assert probe_bad.status_code == 200
            assert probe_bad.json()["status"] == "unhealthy"

            await proxy_app.state.flush_telemetry()

        # Verify control plane received forwarded telemetry & heartbeat status
        cp_svc = await cp_http.get("/api/v1/services/inventory-proxy-test")
        assert cp_svc.json()["status"] == "unhealthy"

        cp_metrics = await cp_http.get("/api/v1/services/inventory-proxy-test/metrics")
        assert cp_metrics.status_code == 200
        assert cp_metrics.json()["total_requests"] >= 6

    await upstream_http.aclose()
    await cp_http.aclose()


@pytest.mark.asyncio
async def test_proxy_from_env_and_upstream_connection_error(monkeypatch):
    import httpx

    monkeypatch.setenv("SERVICE_NAME", "sample-inv")
    monkeypatch.setenv("TARGET_SERVICE_URL", "http://upstream-down:8001/")
    monkeypatch.setenv("CONTROL_PLANE_URL", "http://control-plane")
    monkeypatch.setenv("LATENCY_THRESHOLD_MS", "50")
    settings = ProxySettings.from_env()
    assert settings.service_name == "sample-inv"
    assert settings.target_service_url == "http://upstream-down:8001"

    def _connect_error(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("upstream unreachable")

    bad_upstream = AsyncClient(
        transport=httpx.MockTransport(_connect_error),
        base_url="http://upstream-down:8001",
    )
    cp_http = AsyncClient(
        transport=ASGITransport(app=control_plane_app),
        base_url="http://control-plane",
    )
    cp_client = ControlPlaneClient(base_url="http://control-plane", http_client=cp_http)

    proxy_app = create_proxy_app(
        settings=settings,
        upstream_client=bad_upstream,
        control_plane_client=cp_client,
    )
    async with (
        proxy_app.router.lifespan_context(proxy_app),
        AsyncClient(
            transport=ASGITransport(app=proxy_app),
            base_url="http://proxy",
        ) as pc,
    ):
        resp = await pc.get("/items")
        assert resp.status_code == 502
        assert resp.json()["status"] == "degraded"

        probe = await pc.post("/_proxy/probe")
        assert probe.status_code == 200
        assert probe.json()["status"] == "unhealthy"

    await bad_upstream.aclose()
    await cp_http.aclose()


@pytest.mark.asyncio
async def test_sample_target_service_endpoints():
    from samples.target_service import app as sample_app

    async with AsyncClient(transport=ASGITransport(app=sample_app), base_url="http://sample") as c:
        h = await c.get("/health")
        assert h.status_code == 200
        assert h.json()["service"] == "inventory-service"

        ok = await c.get("/items?mode=healthy")
        assert ok.status_code == 200
        assert len(ok.json()["items"]) == 2

        err = await c.get("/items?mode=error")
        assert err.status_code == 503
