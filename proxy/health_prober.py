import asyncio
import contextlib
import logging
import time
from typing import Any

import httpx

from proxy.config import ProxySettings
from proxy.resources import sample_resource_usage
from sdk.client import ControlPlaneClient
from sdk.tracker import TrafficTracker

logger = logging.getLogger(__name__)


class HealthProber:
    """Periodically probes the target service's health endpoint and sends heartbeats."""

    def __init__(
        self,
        settings: ProxySettings,
        upstream_client: httpx.AsyncClient,
        control_plane_client: ControlPlaneClient,
        tracker: TrafficTracker,
    ) -> None:
        self.settings = settings
        self.upstream_client = upstream_client
        self.control_plane_client = control_plane_client
        self.tracker = tracker
        self.current_status = "unknown"
        self.last_probe_latency_ms: float | None = None
        self._task: asyncio.Task[None] | None = None
        self._running = False

    async def probe_once(self) -> dict[str, Any]:
        """Execute a single active health check against the target service and report heartbeat."""
        health_path = self.settings.health_endpoint
        target_base = self.settings.target_service_url.rstrip("/")
        url = f"{target_base}{health_path}"

        start = time.perf_counter()
        status = "unhealthy"
        timeout_s = self.settings.request_timeout_ms / 1000.0
        try:
            resp = await asyncio.wait_for(
                self.upstream_client.get(url, timeout=timeout_s),
                timeout=timeout_s,
            )
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            self.last_probe_latency_ms = round(elapsed_ms, 2)
            if resp.status_code < 400:
                status = (
                    "degraded"
                    if elapsed_ms > self.settings.latency_threshold_ms
                    else "healthy"
                )
            else:
                status = "unhealthy"
        except (TimeoutError, httpx.HTTPError) as exc:
            self.last_probe_latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
            logger.debug("Health probe error for '%s': %s", self.settings.service_name, exc)
            status = "unhealthy"

        self.current_status = status
        cpu_pct, mem_pct = sample_resource_usage()
        await self.control_plane_client.send_heartbeat(
            service_name=self.settings.service_name,
            status=status,
            cpu_pct=cpu_pct,
            memory_pct=mem_pct,
            active_connections=self.tracker.active_connections,
            rps=self.tracker.current_rps(),
            queue_depth=0,
        )
        return {
            "service_name": self.settings.service_name,
            "status": status,
            "latency_ms": self.last_probe_latency_ms,
            "cpu_pct": cpu_pct,
            "memory_pct": mem_pct,
        }

    async def _loop(self) -> None:
        while self._running:
            await self.probe_once()
            await asyncio.sleep(self.settings.health_probe_interval_seconds)

    def start(self) -> None:
        if not self._running:
            self._running = True
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
