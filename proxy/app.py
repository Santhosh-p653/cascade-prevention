import asyncio
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from proxy.config import ProxySettings
from proxy.health_prober import HealthProber
from sdk.circuit_breaker import CircuitBreaker, CircuitBreakerOpenException
from sdk.client import ControlPlaneClient
from sdk.middleware import build_fallback_body
from sdk.tracker import TrafficTracker

HOP_BY_HOP_HEADERS = frozenset(
    {
        "host",
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "content-length",
    }
)


class UpstreamHttpError(Exception):
    """Raised internally when the upstream service returns a 5xx response."""

    def __init__(self, response: httpx.Response) -> None:
        super().__init__(f"Upstream returned status {response.status_code}")
        self.response = response


def _filter_headers(headers: Any) -> dict[str, str]:
    return {k: v for k, v in headers.items() if k.lower() not in HOP_BY_HOP_HEADERS}


def create_proxy_app(
    settings: ProxySettings | None = None,
    upstream_client: httpx.AsyncClient | None = None,
    control_plane_client: ControlPlaneClient | None = None,
) -> FastAPI:
    """Create a configurable FastAPI Sidecar Proxy wrapping a target upstream service."""
    cfg = settings or ProxySettings.from_env()
    owns_upstream = upstream_client is None
    owns_cp = control_plane_client is None

    upstream = upstream_client or httpx.AsyncClient(base_url=cfg.target_service_url)
    cp_client = control_plane_client or ControlPlaneClient(base_url=cfg.control_plane_url)
    tracker = TrafficTracker()
    breaker = CircuitBreaker(
        failure_threshold=cfg.error_threshold_count,
        recovery_cooldown_seconds=cfg.recovery_cooldown_seconds,
        name=f"{cfg.service_name}-proxy-breaker",
    )
    prober = HealthProber(
        settings=cfg,
        upstream_client=upstream,
        control_plane_client=cp_client,
        tracker=tracker,
    )
    pending_tasks: set[asyncio.Task[Any]] = set()

    async def flush_telemetry() -> None:
        if pending_tasks:
            await asyncio.gather(*list(pending_tasks), return_exceptions=True)

    def schedule_telemetry(endpoint: str, status_code: int, duration_ms: float) -> None:
        task = asyncio.create_task(
            cp_client.forward_telemetry(
                service_name=cfg.service_name,
                endpoint=endpoint,
                status_code=status_code,
                duration_ms=duration_ms,
                active_connections=tracker.active_connections,
                rps=tracker.current_rps(),
            )
        )
        pending_tasks.add(task)
        task.add_done_callback(pending_tasks.discard)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if cfg.auto_register:
            await cp_client.register_service(cfg)
        prober.start()
        try:
            yield
        finally:
            await prober.stop()
            await flush_telemetry()
            if owns_upstream:
                await upstream.aclose()
            if owns_cp:
                await cp_client.close()

    proxy_app = FastAPI(
        title=f"Cascade Sidecar Proxy ({cfg.service_name})",
        version="1.0.0",
        lifespan=lifespan,
    )
    proxy_app.state.settings = cfg
    proxy_app.state.breaker = breaker
    proxy_app.state.prober = prober
    proxy_app.state.tracker = tracker
    proxy_app.state.flush_telemetry = flush_telemetry

    @proxy_app.get("/_proxy/health")
    def proxy_health() -> dict[str, Any]:
        return {
            "status": "ok",
            "service_name": cfg.service_name,
            "target_service_url": cfg.target_service_url,
            "upstream_status": prober.current_status,
            "circuit_state": breaker.state.value,
            "active_connections": tracker.active_connections,
            "rps": tracker.current_rps(),
        }

    @proxy_app.post("/_proxy/probe")
    async def trigger_probe() -> dict[str, Any]:
        return await prober.probe_once()

    @proxy_app.api_route(
        "/{path:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
    )
    async def forward_request(request: Request, path: str) -> Response:
        endpoint = f"/{path}" if path else "/"
        target_url = f"{cfg.target_service_url.rstrip('/')}{endpoint}"
        body = await request.body()
        req_headers = _filter_headers(request.headers)

        async def _call_upstream() -> httpx.Response:
            timeout_s = cfg.request_timeout_ms / 1000.0
            resp = await asyncio.wait_for(
                upstream.request(
                    method=request.method,
                    url=target_url,
                    params=request.query_params,
                    headers=req_headers,
                    content=body,
                    timeout=timeout_s,
                ),
                timeout=timeout_s,
            )
            if resp.status_code >= 500:
                raise UpstreamHttpError(resp)
            return resp

        start = time.perf_counter()
        tracker.enter_request()
        recorded_status = 500

        try:
            upstream_resp = await breaker.call(_call_upstream)
            recorded_status = upstream_resp.status_code
            return Response(
                content=upstream_resp.content,
                status_code=upstream_resp.status_code,
                headers=_filter_headers(upstream_resp.headers),
                media_type=upstream_resp.headers.get("content-type"),
            )
        except CircuitBreakerOpenException:
            recorded_status = cfg.fallback_status_code
            payload = json.loads(
                build_fallback_body(cfg.service_name, cfg.fallback_message, circuit_open=True)
            )
            return JSONResponse(
                status_code=recorded_status,
                content=payload,
                headers={"X-Cascade-Fallback": "true"},
            )
        except (TimeoutError, httpx.TimeoutException):
            recorded_status = 504
            payload = json.loads(
                build_fallback_body(
                    cfg.service_name,
                    f"Upstream timed out after {cfg.request_timeout_ms}ms",
                    circuit_open=breaker.state.value == "OPEN",
                )
            )
            return JSONResponse(status_code=504, content=payload)
        except UpstreamHttpError as exc:
            recorded_status = exc.response.status_code
            return Response(
                content=exc.response.content,
                status_code=exc.response.status_code,
                headers=_filter_headers(exc.response.headers),
                media_type=exc.response.headers.get("content-type"),
            )
        except httpx.HTTPError as exc:
            recorded_status = 502
            payload = json.loads(
                build_fallback_body(
                    cfg.service_name,
                    f"Upstream connection error: {exc}",
                    circuit_open=breaker.state.value == "OPEN",
                )
            )
            return JSONResponse(status_code=502, content=payload)
        finally:
            duration_ms = (time.perf_counter() - start) * 1000.0
            tracker.exit_request()
            schedule_telemetry(endpoint, recorded_status, duration_ms)

    return proxy_app
