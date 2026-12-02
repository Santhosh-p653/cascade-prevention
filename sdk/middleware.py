import asyncio
import json
import time
from collections.abc import Iterable
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from sdk.circuit_breaker import CircuitBreaker, CircuitBreakerOpenException
from sdk.client import ControlPlaneClient, PluginConfig
from sdk.tracker import TrafficTracker


class UpstreamFailureError(Exception):
    """Raised internally when a wrapped ASGI handler returns a 5xx response."""

    def __init__(self, status_code: int, body: bytes, headers: list[tuple[bytes, bytes]]) -> None:
        super().__init__(f"Upstream returned status {status_code}")
        self.status_code = status_code
        self.body = body
        self.headers = headers


def build_fallback_body(service_name: str, message: str, circuit_open: bool) -> bytes:
    """Create a deterministic JSON fallback payload."""
    payload = {
        "status": "degraded",
        "service": service_name,
        "circuit_open": circuit_open,
        "data": message,
    }
    return json.dumps(payload).encode("utf-8")


class CascadeResilienceMiddleware:
    """ASGI middleware providing circuit breaking, timeouts, and telemetry forwarding."""

    def __init__(
        self,
        app: ASGIApp,
        config: PluginConfig,
        control_plane_client: ControlPlaneClient | None = None,
        exclude_paths: Iterable[str] = ("/health", "/healthz"),
    ) -> None:
        self.app = app
        self.config = config
        self.client = control_plane_client or ControlPlaneClient(config.control_plane_url)
        self.exclude_paths = set(exclude_paths)
        self.tracker = TrafficTracker()
        self.breaker = CircuitBreaker(
            failure_threshold=config.error_threshold_count,
            recovery_cooldown_seconds=config.recovery_cooldown_seconds,
            name=f"{config.service_name}-sdk-breaker",
        )
        self._pending_tasks: set[asyncio.Task[Any]] = set()

    def _schedule_telemetry(self, endpoint: str, status_code: int, duration_ms: float) -> None:
        task = asyncio.create_task(
            self.client.forward_telemetry(
                service_name=self.config.service_name,
                endpoint=endpoint,
                status_code=status_code,
                duration_ms=duration_ms,
                active_connections=self.tracker.active_connections,
                rps=self.tracker.current_rps(),
            )
        )
        self._pending_tasks.add(task)
        task.add_done_callback(self._pending_tasks.discard)

    async def flush_telemetry(self) -> None:
        """Await any pending background telemetry tasks (useful in shutdown and tests)."""
        if self._pending_tasks:
            await asyncio.gather(*list(self._pending_tasks), return_exceptions=True)

    async def _send_json_response(
        self,
        send: Send,
        status_code: int,
        body: bytes,
        extra_headers: list[tuple[bytes, bytes]] | None = None,
    ) -> None:
        headers: list[tuple[bytes, bytes]] = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode("ascii")),
        ]
        if extra_headers:
            headers.extend(extra_headers)
        await send({"type": "http.response.start", "status": status_code, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") in self.exclude_paths:
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "/")
        start = time.perf_counter()
        self.tracker.enter_request()
        recorded_status = 500

        async def _invoke_app() -> tuple[int, list[tuple[bytes, bytes]], list[bytes]]:
            captured_status = 200
            captured_headers: list[tuple[bytes, bytes]] = []
            chunks: list[bytes] = []

            async def _capture_send(message: Message) -> None:
                nonlocal captured_status, captured_headers
                if message["type"] == "http.response.start":
                    captured_status = message["status"]
                    captured_headers = list(message.get("headers", []))
                elif message["type"] == "http.response.body":
                    chunks.append(message.get("body", b""))

            await asyncio.wait_for(
                self.app(scope, receive, _capture_send),
                timeout=self.config.request_timeout_ms / 1000.0,
            )
            if captured_status >= 500:
                raise UpstreamFailureError(captured_status, b"".join(chunks), captured_headers)
            return captured_status, captured_headers, chunks

        try:
            status_code, headers, chunks = await self.breaker.call(_invoke_app)
            recorded_status = status_code
            await send({"type": "http.response.start", "status": status_code, "headers": headers})
            await send({"type": "http.response.body", "body": b"".join(chunks)})
        except CircuitBreakerOpenException:
            recorded_status = self.config.fallback_status_code
            body = build_fallback_body(
                self.config.service_name,
                self.config.fallback_message,
                circuit_open=True,
            )
            await self._send_json_response(
                send,
                recorded_status,
                body,
                extra_headers=[(b"x-cascade-fallback", b"true")],
            )
        except TimeoutError:
            recorded_status = 504
            body = build_fallback_body(
                self.config.service_name,
                f"Request timed out after {self.config.request_timeout_ms}ms",
                circuit_open=self.breaker.state.value == "OPEN",
            )
            await self._send_json_response(send, 504, body)
        except UpstreamFailureError as exc:
            recorded_status = exc.status_code
            await send(
                {"type": "http.response.start", "status": exc.status_code, "headers": exc.headers}
            )
            await send({"type": "http.response.body", "body": exc.body})
        finally:
            duration_ms = (time.perf_counter() - start) * 1000.0
            self.tracker.exit_request()
            self._schedule_telemetry(path, recorded_status, duration_ms)
