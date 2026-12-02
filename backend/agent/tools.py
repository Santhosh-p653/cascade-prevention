import json
import math
import time
from typing import TYPE_CHECKING, Any

from langchain_core.tools import BaseTool, tool

from backend.agent.guardrails import ScalingGuardrails

if TYPE_CHECKING:
    from backend.services import ControlPlaneService


def compute_headroom_analysis(
    control_plane: "ControlPlaneService",
    service_name: str,
    target_rps: float = 0.0,
) -> dict[str, Any]:
    """Estimate horizontal vs vertical capacity headroom for a service."""
    service = control_plane.get_service(service_name)
    metrics = control_plane.get_metrics(service_name)
    latest_res = metrics.get("latest_resources") or {}

    cpu_pct = float(latest_res.get("cpu_pct", 0.0))
    mem_pct = float(latest_res.get("memory_pct", 0.0))
    queue_depth = int(latest_res.get("queue_depth", 0))
    observed_rps = float(latest_res.get("rps") or metrics.get("rps") or 0.0)
    desired_rps = target_rps if target_rps > 0.0 else max(observed_rps, 1.0)

    replicas = max(1, service.current_replicas)
    utilization_ratio = max(0.15, cpu_pct / max(1.0, service.cpu_threshold_pct))
    rps_per_replica = (
        max(25.0, (observed_rps / replicas) / utilization_ratio)
        if observed_rps > 0
        else 100.0
    )
    cpu_headroom_pct = round(max(0.0, service.cpu_threshold_pct - cpu_pct), 2)
    mem_headroom_pct = round(max(0.0, service.memory_threshold_pct - mem_pct), 2)

    recommended_strategy = "none"
    recommended_replicas = service.current_replicas
    recommended_cpu = service.cpu_limit_millicores
    recommended_memory = service.memory_limit_mb

    mem_pressured = mem_pct >= service.memory_threshold_pct
    cpu_or_traffic_pressured = (
        cpu_pct >= service.cpu_threshold_pct
        or queue_depth >= service.queue_threshold
        or desired_rps > rps_per_replica * replicas
    )

    if mem_pressured and not cpu_or_traffic_pressured:
        recommended_strategy = "vertical"
        recommended_memory = min(8192, int(math.ceil(service.memory_limit_mb * 1.5)))
    elif cpu_or_traffic_pressured and mem_pressured:
        recommended_strategy = "hybrid"
        needed = math.ceil(desired_rps / max(1.0, rps_per_replica * 0.7))
        recommended_replicas = min(service.max_replicas, max(replicas + 1, needed))
        recommended_cpu = min(4000, int(math.ceil(service.cpu_limit_millicores * 1.25)))
        recommended_memory = min(8192, int(math.ceil(service.memory_limit_mb * 1.5)))
    elif cpu_or_traffic_pressured:
        recommended_strategy = "horizontal"
        load_factor = max(1.25, desired_rps / max(1.0, rps_per_replica * replicas))
        needed = math.ceil(replicas * load_factor)
        recommended_replicas = min(service.max_replicas, max(replicas + 1, needed))
        if (
            recommended_replicas == service.current_replicas
            and cpu_pct >= service.cpu_threshold_pct
        ):
            recommended_strategy = "vertical"
            recommended_cpu = min(4000, int(math.ceil(service.cpu_limit_millicores * 1.5)))

    return {
        "service_name": service_name,
        "current_replicas": service.current_replicas,
        "min_replicas": service.min_replicas,
        "max_replicas": service.max_replicas,
        "cpu_limit_millicores": service.cpu_limit_millicores,
        "memory_limit_mb": service.memory_limit_mb,
        "observed_rps": observed_rps,
        "target_rps": desired_rps,
        "cpu_pct": cpu_pct,
        "memory_pct": mem_pct,
        "queue_depth": queue_depth,
        "cpu_headroom_pct": cpu_headroom_pct,
        "memory_headroom_pct": mem_headroom_pct,
        "recommended_strategy": recommended_strategy,
        "recommended_replicas": recommended_replicas,
        "recommended_cpu_millicores": recommended_cpu,
        "recommended_memory_mb": recommended_memory,
    }


def build_scaling_tools(
    control_plane: "ControlPlaneService",
    guardrails: ScalingGuardrails,
) -> list[BaseTool]:
    """Create LangChain @tool wrappers bound to the ControlPlaneService and guardrails."""

    @tool
    def check_service_health(service_name: str) -> str:
        """Inspect registered service health status, circuit breaker state, and incident count."""
        svc = control_plane.get_service(service_name)
        cb = control_plane.get_circuit_status(service_name)
        incidents = control_plane.get_incidents(service_name)
        return json.dumps(
            {
                "service_name": svc.service_name,
                "status": svc.status.value,
                "circuit_state": cb["state"],
                "failure_count": cb["failure_count"],
                "incident_count": len(incidents),
                "latest_incident": incidents[-1].model_dump() if incidents else None,
            }
        )

    @tool
    def get_resource_snapshot(service_name: str, window_seconds: int = 60) -> str:
        """Fetch latency, error rate, RPS, and resource utilization over the requested window."""
        metrics = control_plane.get_metrics(service_name)
        cutoff = time.time() - max(1, window_seconds)
        window_records = [
            r
            for r in control_plane.telemetry.records
            if r.service_name == service_name and r.timestamp >= cutoff
        ]
        return json.dumps(
            {
                "service_name": service_name,
                "window_seconds": window_seconds,
                "window_request_count": len(window_records),
                "avg_latency_ms": metrics["avg_latency_ms"],
                "p95_latency_ms": metrics["p95_latency_ms"],
                "rps": metrics["rps"],
                "error_rate": metrics["error_rate"],
                "latest_resources": metrics.get("latest_resources"),
            }
        )

    @tool
    def estimate_resource_headroom(service_name: str, target_rps: float = 0.0) -> str:
        """Calculate capacity headroom and recommend horizontal vs vertical scaling targets."""
        return json.dumps(compute_headroom_analysis(control_plane, service_name, target_rps))

    @tool
    def propose_scaling_action(
        service_name: str,
        strategy: str,
        target_replicas: int,
        cpu_millicores: int,
        memory_mb: int,
        dry_run: bool = True,
    ) -> str:
        """Validate a proposed horizontal/vertical scaling action against safety guardrails."""
        svc = control_plane.get_service(service_name)
        result = guardrails.validate_proposal(
            service=svc,
            strategy=strategy,
            target_replicas=target_replicas,
            cpu_millicores=cpu_millicores,
            memory_mb=memory_mb,
            dry_run=dry_run,
        )
        return result.model_dump_json()

    return [
        check_service_health,
        get_resource_snapshot,
        estimate_resource_headroom,
        propose_scaling_action,
    ]
