from typing import Any

from backend.monitoring import Incident


class DiagnosticEngine:
    """Prepares structured incident context for AI analysis and rapid operational mitigation."""

    @staticmethod
    def diagnose(incident: Incident, recent_metrics: dict[str, Any]) -> dict[str, Any]:
        error_rate = recent_metrics.get("error_rate", 0)
        reason = incident.reason

        if "Latency" in reason:
            summary = (
                f"Downstream service '{incident.service_name}' latency reached "
                f"{incident.metric_value}ms (threshold: {incident.threshold}ms). "
                "Anomaly points to potential thread pool starvation or IO stall."
            )
            mitigation = "Activate circuit breaker to shed load and throttle upstream retries."
        elif "CPU" in reason or "Traffic" in reason:
            summary = (
                f"Service '{incident.service_name}' hit resource saturation "
                f"({reason}: {incident.metric_value} vs threshold {incident.threshold}). "
                "Indicates high-traffic horizontal scaling demand."
            )
            mitigation = (
                "Consider horizontal scaling (+replicas) while keeping circuit breaker "
                "protection active."
            )
        elif "Memory" in reason:
            summary = (
                f"Service '{incident.service_name}' reported memory pressure at "
                f"{incident.metric_value}% (threshold: {incident.threshold}%). "
                "Points to memory leak or undersized memory limits."
            )
            mitigation = "Consider vertical scaling (+memory limit) and inspect heap/cache growth."
        else:
            summary = (
                f"Repeated 5xx failures detected on '{incident.service_name}'. "
                f"Recent error rate at {error_rate}%."
            )
            mitigation = (
                "Reroute incoming requests to cached read-only fallback and begin "
                "canary health probes."
            )

        return {
            "incident_id": incident.incident_id,
            "service": incident.service_name,
            "detected_at": incident.timestamp,
            "root_cause_hypothesis": summary,
            "suggested_mitigation": mitigation,
            "prompt_payload": {
                "system_role": "Site Reliability Engineer",
                "incident_context": incident.model_dump(),
                "telemetry_context": recent_metrics,
            },
        }
