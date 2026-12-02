import math
import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.db.models import (
    IncidentModel,
    ScalingAuditLogModel,
    ServiceModel,
    TelemetryRollupModel,
)
from backend.monitoring import Incident
from backend.schemas import ServiceResponse


def build_incident_embedding(
    reason: str,
    metric_value: float,
    threshold: float,
    cpu_pct: float = 0.0,
    memory_pct: float = 0.0,
    rps: float = 0.0,
) -> list[float]:
    """Build a deterministic 8-dim normalized incident vector for pgvector similarity search."""
    lower = reason.lower()
    raw = [
        1.0 if "latency" in lower else 0.0,
        1.0 if ("error" in lower or "cascade" in lower) else 0.0,
        1.0 if ("cpu" in lower or "traffic" in lower) else 0.0,
        1.0 if "memory" in lower else 0.0,
        min(2.0, metric_value / max(1.0, threshold)),
        min(1.0, cpu_pct / 100.0),
        min(1.0, memory_pct / 100.0),
        min(1.0, rps / 300.0),
    ]
    norm = math.sqrt(sum(v * v for v in raw)) or 1.0
    return [round(v / norm, 6) for v in raw]


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    norm_a = math.sqrt(sum(x * x for x in a)) or 1.0
    norm_b = math.sqrt(sum(y * y for y in b)) or 1.0
    return round(dot / (norm_a * norm_b), 4)


class OperationalRepository:
    """Async SQLAlchemy 2.0 repository for services, rollups, incidents, and scaling audit logs."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self.session_factory = session_factory

    async def upsert_service(self, service: ServiceResponse) -> ServiceModel:
        async with self.session_factory() as session:
            stmt = select(ServiceModel).where(ServiceModel.service_name == service.service_name)
            existing = (await session.execute(stmt)).scalar_one_or_none()
            if existing is None:
                model = ServiceModel(
                    service_name=service.service_name,
                    base_url=service.base_url,
                    health_endpoint=service.health_endpoint,
                    latency_threshold_ms=service.latency_threshold_ms,
                    error_threshold_count=service.error_threshold_count,
                    cpu_threshold_pct=service.cpu_threshold_pct,
                    memory_threshold_pct=service.memory_threshold_pct,
                    queue_threshold=service.queue_threshold,
                    min_replicas=service.min_replicas,
                    max_replicas=service.max_replicas,
                    current_replicas=service.current_replicas,
                    cpu_limit_millicores=service.cpu_limit_millicores,
                    memory_limit_mb=service.memory_limit_mb,
                    scaling_policy=service.scaling_policy.value,
                    status=service.status.value,
                    last_heartbeat_at=service.last_heartbeat_at,
                )
                session.add(model)
            else:
                existing.base_url = service.base_url
                existing.health_endpoint = service.health_endpoint
                existing.latency_threshold_ms = service.latency_threshold_ms
                existing.error_threshold_count = service.error_threshold_count
                existing.cpu_threshold_pct = service.cpu_threshold_pct
                existing.memory_threshold_pct = service.memory_threshold_pct
                existing.queue_threshold = service.queue_threshold
                existing.min_replicas = service.min_replicas
                existing.max_replicas = service.max_replicas
                existing.current_replicas = service.current_replicas
                existing.cpu_limit_millicores = service.cpu_limit_millicores
                existing.memory_limit_mb = service.memory_limit_mb
                existing.scaling_policy = service.scaling_policy.value
                existing.status = service.status.value
                existing.last_heartbeat_at = service.last_heartbeat_at
                model = existing
            await session.commit()
            await session.refresh(model)
            return model

    async def list_services(self) -> list[ServiceModel]:
        async with self.session_factory() as session:
            result = await session.execute(select(ServiceModel).order_by(ServiceModel.service_name))
            return list(result.scalars().all())

    async def record_rollup(
        self,
        service_name: str,
        window_start: float,
        window_end: float,
        total_requests: int,
        error_count: int,
        avg_latency_ms: float,
        p95_latency_ms: float,
        rps: float,
        cpu_pct: float,
        memory_pct: float,
        queue_depth: int,
    ) -> TelemetryRollupModel:
        async with self.session_factory() as session:
            model = TelemetryRollupModel(
                service_name=service_name,
                window_start=window_start,
                window_end=window_end,
                total_requests=total_requests,
                error_count=error_count,
                avg_latency_ms=avg_latency_ms,
                p95_latency_ms=p95_latency_ms,
                rps=rps,
                cpu_pct=cpu_pct,
                memory_pct=memory_pct,
                queue_depth=queue_depth,
            )
            session.add(model)
            await session.commit()
            await session.refresh(model)
            return model

    async def list_rollups(self, service_name: str, limit: int = 20) -> list[TelemetryRollupModel]:
        async with self.session_factory() as session:
            stmt = (
                select(TelemetryRollupModel)
                .where(TelemetryRollupModel.service_name == service_name)
                .order_by(TelemetryRollupModel.window_end.desc())
                .limit(limit)
            )
            return list((await session.execute(stmt)).scalars().all())

    async def save_incident(
        self,
        incident: Incident,
        diagnosis_summary: str | None = None,
        embedding: list[float] | None = None,
    ) -> IncidentModel:
        async with self.session_factory() as session:
            stmt = select(IncidentModel).where(IncidentModel.incident_id == incident.incident_id)
            existing = (await session.execute(stmt)).scalar_one_or_none()
            if existing is None:
                model = IncidentModel(
                    incident_id=incident.incident_id,
                    service_name=incident.service_name,
                    reason=incident.reason,
                    metric_value=incident.metric_value,
                    threshold=incident.threshold,
                    timestamp=incident.timestamp,
                    diagnosis_summary=diagnosis_summary,
                    embedding=embedding,
                )
                session.add(model)
            else:
                existing.diagnosis_summary = diagnosis_summary
                existing.embedding = embedding
                model = existing
            await session.commit()
            await session.refresh(model)
            return model

    async def find_similar_incidents(
        self,
        query_embedding: list[float],
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        async with self.session_factory() as session:
            stmt = select(IncidentModel).where(IncidentModel.embedding.is_not(None))
            rows = list((await session.execute(stmt)).scalars().all())
            scored: list[dict[str, Any]] = []
            for row in rows:
                if row.embedding is None:
                    continue
                scored.append(
                    {
                        "incident_id": row.incident_id,
                        "service_name": row.service_name,
                        "reason": row.reason,
                        "metric_value": row.metric_value,
                        "threshold": row.threshold,
                        "diagnosis_summary": row.diagnosis_summary,
                        "similarity": _cosine_similarity(query_embedding, row.embedding),
                    }
                )
            scored.sort(key=lambda item: float(item["similarity"]), reverse=True)
            return scored[:limit]

    async def record_scaling_audit(
        self,
        action_id: str,
        service_name: str,
        incident_id: str | None,
        strategy: str,
        previous_replicas: int,
        target_replicas: int,
        previous_cpu_millicores: int,
        target_cpu_millicores: int,
        previous_memory_mb: int,
        target_memory_mb: int,
        dry_run: bool,
        policy: str,
        status: str,
        adapter_name: str,
        message: str,
        created_at: float | None = None,
    ) -> ScalingAuditLogModel:
        async with self.session_factory() as session:
            model = ScalingAuditLogModel(
                action_id=action_id,
                service_name=service_name,
                incident_id=incident_id,
                strategy=strategy,
                previous_replicas=previous_replicas,
                target_replicas=target_replicas,
                previous_cpu_millicores=previous_cpu_millicores,
                target_cpu_millicores=target_cpu_millicores,
                previous_memory_mb=previous_memory_mb,
                target_memory_mb=target_memory_mb,
                dry_run=dry_run,
                policy=policy,
                status=status,
                adapter_name=adapter_name,
                message=message,
                created_at=created_at if created_at is not None else time.time(),
            )
            session.add(model)
            await session.commit()
            await session.refresh(model)
            return model

    async def list_scaling_audits(
        self,
        service_name: str | None = None,
    ) -> list[ScalingAuditLogModel]:
        async with self.session_factory() as session:
            stmt = select(ScalingAuditLogModel).order_by(ScalingAuditLogModel.created_at.desc())
            if service_name is not None:
                stmt = stmt.where(ScalingAuditLogModel.service_name == service_name)
            return list((await session.execute(stmt)).scalars().all())
