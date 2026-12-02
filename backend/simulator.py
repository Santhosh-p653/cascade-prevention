import asyncio
from typing import Any

from fastapi import HTTPException

SIMULATION_MODES = (
    "healthy",
    "slow",
    "timeout",
    "error",
    "traffic_spike",
    "cpu_saturation",
    "memory_leak",
    "downstream_down",
)


class ServiceSimulator:
    """Simulates healthy, slow, high-traffic, and failing downstream dependencies."""

    @staticmethod
    def build_resource_profile(
        mode: str,
        replicas: int = 1,
        cpu_limit_millicores: int = 500,
        memory_limit_mb: int = 512,
    ) -> dict[str, Any]:
        """Compute deterministic resource telemetry for a simulation mode and capacity."""
        effective_replicas = max(1, replicas)
        cpu_scale = 500.0 / max(50, cpu_limit_millicores)
        mem_scale = 512.0 / max(64, memory_limit_mb)

        profiles: dict[str, dict[str, Any]] = {
            "healthy": {
                "cpu_pct": min(100.0, round(22.0 / effective_replicas * cpu_scale, 2)),
                "memory_pct": min(100.0, round(35.0 * mem_scale, 2)),
                "active_connections": max(1, round(15 / effective_replicas)),
                "rps": 40.0,
                "queue_depth": 0,
            },
            "slow": {
                "cpu_pct": min(100.0, round(68.0 / effective_replicas * cpu_scale, 2)),
                "memory_pct": min(100.0, round(48.0 * mem_scale, 2)),
                "active_connections": max(5, round(65 / effective_replicas)),
                "rps": 85.0,
                "queue_depth": max(0, round(15 / effective_replicas)),
            },
            "timeout": {
                "cpu_pct": min(100.0, round(74.0 / effective_replicas * cpu_scale, 2)),
                "memory_pct": min(100.0, round(52.0 * mem_scale, 2)),
                "active_connections": max(10, round(110 / effective_replicas)),
                "rps": 95.0,
                "queue_depth": max(5, round(28 / effective_replicas)),
            },
            "error": {
                "cpu_pct": 18.0,
                "memory_pct": 30.0,
                "active_connections": 12,
                "rps": 35.0,
                "queue_depth": 2,
            },
            "traffic_spike": {
                "cpu_pct": min(100.0, round(92.0 / effective_replicas * cpu_scale, 2)),
                "memory_pct": min(100.0, round(62.0 * mem_scale, 2)),
                "active_connections": max(10, round(180 / effective_replicas)),
                "rps": 240.0,
                "queue_depth": max(0, round(45 / effective_replicas)),
            },
            "cpu_saturation": {
                "cpu_pct": min(100.0, round(96.0 * cpu_scale, 2)),
                "memory_pct": min(100.0, round(58.0 * mem_scale, 2)),
                "active_connections": max(10, round(120 / effective_replicas)),
                "rps": 140.0,
                "queue_depth": max(2, round(24 / effective_replicas)),
            },
            "memory_leak": {
                "cpu_pct": min(100.0, round(42.0 * cpu_scale, 2)),
                "memory_pct": min(100.0, round(93.0 * mem_scale, 2)),
                "active_connections": 40,
                "rps": 55.0,
                "queue_depth": 6,
            },
            "downstream_down": {
                "cpu_pct": 10.0,
                "memory_pct": 25.0,
                "active_connections": 4,
                "rps": 30.0,
                "queue_depth": 0,
            },
        }
        if mode not in profiles:
            raise ValueError(f"Unknown simulation mode: {mode}")
        return profiles[mode]

    @staticmethod
    async def mock_call(
        mode: str,
        replicas: int = 1,
    ) -> dict:
        """Simulate a downstream service call for the given scenario mode."""
        if mode == "healthy":
            await asyncio.sleep(0.02)
            return {"status": "success", "data": "Order processed"}

        if mode == "slow":
            await asyncio.sleep(0.45)
            return {"status": "success", "data": "Order processed slowly"}

        if mode == "timeout":
            await asyncio.sleep(0.60)
            raise TimeoutError("Downstream dependency timed out after 600ms")

        if mode in ("error", "downstream_down"):
            await asyncio.sleep(0.01)
            raise HTTPException(status_code=503, detail="Downstream service unavailable")

        if mode == "traffic_spike":
            delay = max(0.04, 0.36 / max(1, replicas))
            await asyncio.sleep(delay)
            return {
                "status": "degraded" if delay > 0.25 else "success",
                "data": "Processed under high traffic load",
            }

        if mode == "cpu_saturation":
            await asyncio.sleep(0.35)
            return {"status": "degraded", "data": "Processed under CPU saturation"}

        if mode == "memory_leak":
            await asyncio.sleep(0.18)
            return {"status": "degraded", "data": "Processed under high memory pressure"}

        raise ValueError(f"Unknown simulation mode: {mode}")

    @classmethod
    async def simulate_scenario(
        cls,
        mode: str,
        replicas: int = 1,
        cpu_limit_millicores: int = 500,
        memory_limit_mb: int = 512,
    ) -> tuple[dict, dict[str, Any]]:
        """Run a simulated call and return both payload and resource profile."""
        profile = cls.build_resource_profile(
            mode=mode,
            replicas=replicas,
            cpu_limit_millicores=cpu_limit_millicores,
            memory_limit_mb=memory_limit_mb,
        )
        result = await cls.mock_call(mode=mode, replicas=replicas)
        return result, profile
