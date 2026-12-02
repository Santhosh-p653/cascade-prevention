import time
from typing import Any

from fastapi import HTTPException

from backend.agent.graph import ScalingAgentWorkflow
from backend.agent.guardrails import ScalingGuardrails
from backend.circuit_breaker import CircuitBreaker, CircuitBreakerOpenException
from backend.db.repository import _cosine_similarity, build_incident_embedding
from backend.diagnostics import DiagnosticEngine
from backend.monitoring import Incident, TelemetryStore
from backend.registry import ServiceNotFoundError, ServiceRegistry
from backend.scaling.adapter import (
    ScalingAdapter,
    ScalingExecutionResult,
    ScalingRequest,
    SimulatorScalingAdapter,
)
from backend.schemas import (
    HeartbeatRequest,
    HeartbeatResponse,
    ScalingExecuteRequest,
    ScalingPolicy,
    ServiceCreate,
    ServiceHealthStatus,
    ServiceResponse,
    ServiceUpdate,
    TelemetryIngestRequest,
    TelemetryIngestResponse,
)
from backend.simulator import ServiceSimulator


async def fallback_response(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Standard degraded response returned when a service circuit breaker is open."""
    return {
        "status": "degraded",
        "data": "Cached response (Circuit Breaker active)",
        "circuit_open": True,
    }


class ControlPlaneService:
    """Coordinates service registry, per-service circuit breakers, telemetry, and diagnostics."""

    def __init__(self) -> None:
        self.registry = ServiceRegistry(seed_defaults=True)
        self.telemetry = TelemetryStore(latency_threshold_ms=300.0, error_threshold_count=3)
        self.breakers: dict[str, CircuitBreaker] = {}
        self.agent_guardrails = ScalingGuardrails(cooldown_seconds=60.0)
        self.agent_workflow = ScalingAgentWorkflow(
            control_plane=self,
            guardrails=self.agent_guardrails,
        )
        self.scaling_adapter: ScalingAdapter = SimulatorScalingAdapter(self.registry)
        self.scaling_audits: list[dict[str, Any]] = []
        self._ensure_breaker("order-service")

    def _ensure_breaker(
        self,
        service_name: str,
        failure_threshold: int | None = None,
    ) -> CircuitBreaker:
        if service_name not in self.breakers:
            threshold = failure_threshold
            if threshold is None:
                try:
                    threshold = self.registry.get(service_name).error_threshold_count
                except ServiceNotFoundError:
                    threshold = 3
            self.breakers[service_name] = CircuitBreaker(
                failure_threshold=threshold,
                recovery_cooldown_seconds=3.0,
                name=f"{service_name}-breaker",
            )
        elif failure_threshold is not None:
            self.breakers[service_name].failure_threshold = failure_threshold
        return self.breakers[service_name]

    def _enrich_service(self, service: ServiceResponse) -> ServiceResponse:
        breaker = self._ensure_breaker(service.service_name, service.error_threshold_count)
        return service.model_copy(update={"circuit_state": breaker.state.value})

    def register_service(self, payload: ServiceCreate) -> ServiceResponse:
        created = self.registry.create(payload)
        self._ensure_breaker(created.service_name, created.error_threshold_count)
        return self._enrich_service(created)

    def list_services(self) -> list[ServiceResponse]:
        return [self._enrich_service(svc) for svc in self.registry.list_all()]

    def get_service(self, service_name: str) -> ServiceResponse:
        return self._enrich_service(self.registry.get(service_name))

    def update_service(self, service_name: str, payload: ServiceUpdate) -> ServiceResponse:
        updated = self.registry.update(service_name, payload)
        self._ensure_breaker(service_name, updated.error_threshold_count)
        return self._enrich_service(updated)

    def delete_service(self, service_name: str) -> None:
        self.registry.delete(service_name)
        self.breakers.pop(service_name, None)

    def _derive_health_status(
        self,
        status_code: int,
        duration_ms: float,
        latency_threshold_ms: float,
    ) -> ServiceHealthStatus:
        if status_code >= 500:
            return ServiceHealthStatus.UNHEALTHY
        if duration_ms > latency_threshold_ms:
            return ServiceHealthStatus.DEGRADED
        return ServiceHealthStatus.HEALTHY

    def ingest_telemetry(
        self,
        service_name: str,
        payload: TelemetryIngestRequest,
    ) -> TelemetryIngestResponse:
        service = self.registry.get(service_name)
        new_incidents = self.telemetry.record_request(
            service=service_name,
            endpoint=payload.endpoint,
            status_code=payload.status_code,
            duration_ms=payload.duration_ms,
            latency_threshold_ms=service.latency_threshold_ms,
            error_threshold_count=service.error_threshold_count,
        )
        if payload.cpu_pct is not None or payload.memory_pct is not None:
            new_incidents.extend(
                self.telemetry.record_resource_snapshot(
                    service=service_name,
                    cpu_pct=payload.cpu_pct if payload.cpu_pct is not None else 0.0,
                    memory_pct=payload.memory_pct if payload.memory_pct is not None else 0.0,
                    active_connections=payload.active_connections or 0,
                    rps=payload.rps or 0.0,
                    queue_depth=payload.queue_depth or 0,
                    cpu_threshold_pct=service.cpu_threshold_pct,
                    memory_threshold_pct=service.memory_threshold_pct,
                    queue_threshold=service.queue_threshold,
                )
            )
        derived = self._derive_health_status(
            status_code=payload.status_code,
            duration_ms=payload.duration_ms,
            latency_threshold_ms=service.latency_threshold_ms,
        )
        updated = self.registry.update_status(service_name, derived)
        breaker = self._ensure_breaker(service_name, service.error_threshold_count)
        return TelemetryIngestResponse(
            service=self._enrich_service(updated),
            circuit_state=breaker.state.value,
            new_incidents=[inc.model_dump() for inc in new_incidents],
        )

    def ingest_heartbeat(self, service_name: str, payload: HeartbeatRequest) -> HeartbeatResponse:
        service = self.registry.update_status(service_name, payload.status)
        new_incidents = self.telemetry.record_resource_snapshot(
            service=service_name,
            cpu_pct=payload.cpu_pct,
            memory_pct=payload.memory_pct,
            active_connections=payload.active_connections,
            rps=payload.rps,
            queue_depth=payload.queue_depth,
            cpu_threshold_pct=service.cpu_threshold_pct,
            memory_threshold_pct=service.memory_threshold_pct,
            queue_threshold=service.queue_threshold,
        )
        latest_resources = self.telemetry.get_latest_resource_snapshot(service_name)
        assert latest_resources is not None
        return HeartbeatResponse(
            service=self._enrich_service(service),
            latest_resources=latest_resources,
            new_incidents=[inc.model_dump() for inc in new_incidents],
        )

    async def simulate_service(self, service_name: str, mode: str) -> dict[str, Any]:
        service = self.registry.get(service_name)
        breaker = self._ensure_breaker(service_name, service.error_threshold_count)

        resource_profile = ServiceSimulator.build_resource_profile(
            mode=mode,
            replicas=service.current_replicas,
            cpu_limit_millicores=service.cpu_limit_millicores,
            memory_limit_mb=service.memory_limit_mb,
        )

        start = time.time()
        status_code = 200
        response_data: Any = None

        try:
            response_data = await breaker.call(
                ServiceSimulator.mock_call,
                mode=mode,
                replicas=service.current_replicas,
                fallback=fallback_response,
            )
            if isinstance(response_data, dict) and response_data.get("circuit_open"):
                status_code = 503
        except CircuitBreakerOpenException:
            status_code = 503
            response_data = await fallback_response()
        except (TimeoutError, HTTPException) as exc:
            status_code = 504 if isinstance(exc, TimeoutError) else exc.status_code
            response_data = {"status": "error", "message": str(exc)}
        except Exception as exc:  # noqa: BLE001
            status_code = 500
            response_data = {"status": "error", "message": str(exc)}
        finally:
            duration_ms = (time.time() - start) * 1000.0
            self.telemetry.record_request(
                service=service_name,
                endpoint="/simulate",
                status_code=status_code,
                duration_ms=duration_ms,
                latency_threshold_ms=service.latency_threshold_ms,
                error_threshold_count=service.error_threshold_count,
            )
            self.telemetry.record_resource_snapshot(
                service=service_name,
                cpu_pct=resource_profile["cpu_pct"],
                memory_pct=resource_profile["memory_pct"],
                active_connections=resource_profile["active_connections"],
                rps=resource_profile["rps"],
                queue_depth=resource_profile["queue_depth"],
                cpu_threshold_pct=service.cpu_threshold_pct,
                memory_threshold_pct=service.memory_threshold_pct,
                queue_threshold=service.queue_threshold,
            )
            derived_status = self._derive_health_status(
                status_code=status_code,
                duration_ms=duration_ms,
                latency_threshold_ms=service.latency_threshold_ms,
            )
            self.registry.update_status(service_name, derived_status)

        return {
            "service_name": service_name,
            "duration_ms": round(duration_ms, 2),
            "status_code": status_code,
            "circuit_state": breaker.state.value,
            "resources": resource_profile,
            "data": response_data,
        }

    def get_metrics(self, service_name: str | None = None) -> dict[str, Any]:
        if service_name is not None:
            self.registry.get(service_name)
        return self.telemetry.get_metrics_summary(service=service_name)

    def get_incidents(self, service_name: str | None = None) -> list[Incident]:
        return self.telemetry.get_incidents(service=service_name)

    def get_circuit_status(self, service_name: str = "order-service") -> dict[str, Any]:
        self.registry.get(service_name)
        return self._ensure_breaker(service_name).get_status()

    def get_all_circuits(self) -> dict[str, dict[str, Any]]:
        return {name: breaker.get_status() for name, breaker in self.breakers.items()}

    def get_incident(self, incident_id: str) -> Incident:
        matches = [inc for inc in self.telemetry.get_incidents() if inc.incident_id == incident_id]
        if not matches:
            raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")
        return matches[0]

    def diagnose_incident(self, incident_id: str) -> dict[str, Any]:
        incident = self.get_incident(incident_id)
        metrics = self.telemetry.get_metrics_summary(service=incident.service_name)
        return DiagnosticEngine.diagnose(incident, metrics)

    def find_similar_incidents(self, incident_id: str, limit: int = 5) -> list[dict[str, Any]]:
        target = self.get_incident(incident_id)
        target_vec = build_incident_embedding(
            reason=target.reason,
            metric_value=target.metric_value,
            threshold=target.threshold,
        )
        scored: list[dict[str, Any]] = []
        for inc in self.telemetry.get_incidents():
            if inc.incident_id == incident_id:
                continue
            vec = build_incident_embedding(
                reason=inc.reason,
                metric_value=inc.metric_value,
                threshold=inc.threshold,
            )
            scored.append(
                {
                    "incident_id": inc.incident_id,
                    "service_name": inc.service_name,
                    "reason": inc.reason,
                    "metric_value": inc.metric_value,
                    "threshold": inc.threshold,
                    "similarity": _cosine_similarity(target_vec, vec),
                }
            )
        scored.sort(key=lambda item: float(item["similarity"]), reverse=True)
        return scored[:limit]

    async def execute_scaling(self, payload: ScalingExecuteRequest) -> ScalingExecutionResult:
        service = self.registry.get(payload.service_name)
        is_dry_run = not (payload.approve or service.scaling_policy == ScalingPolicy.AUTO_SCALE)
        checked = self.agent_guardrails.validate_proposal(
            service=service,
            strategy=payload.strategy,
            target_replicas=payload.target_replicas,
            cpu_millicores=payload.cpu_millicores,
            memory_mb=payload.memory_mb,
            dry_run=is_dry_run,
        )
        if not checked.approved:
            raise HTTPException(status_code=409, detail=checked.reason)

        result = await self.scaling_adapter.apply_scaling(
            ScalingRequest(
                service_name=payload.service_name,
                strategy=checked.strategy,
                target_replicas=checked.target_replicas,
                cpu_millicores=checked.cpu_millicores,
                memory_mb=checked.memory_mb,
                dry_run=is_dry_run,
                incident_id=payload.incident_id,
            )
        )
        if result.applied:
            self.agent_guardrails.record_action(payload.service_name)

        self.scaling_audits.insert(
            0,
            {
                **result.model_dump(),
                "incident_id": payload.incident_id,
                "policy": service.scaling_policy.value,
                "status": "applied" if result.applied else "dry_run",
            },
        )
        return result

    def get_scaling_audits(self, service_name: str | None = None) -> list[dict[str, Any]]:
        if service_name is None:
            return self.scaling_audits
        return [a for a in self.scaling_audits if a["service_name"] == service_name]

    def reset(self) -> None:
        self.registry.clear(seed_defaults=True)
        self.telemetry.clear()
        self.breakers.clear()
        self.agent_guardrails.clear()
        self.scaling_audits.clear()
        self._ensure_breaker("order-service")


control_plane = ControlPlaneService()
