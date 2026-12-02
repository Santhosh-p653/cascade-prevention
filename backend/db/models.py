import json
from typing import Any

from pgvector.sqlalchemy import Vector  # type: ignore[import-untyped]
from sqlalchemy import Boolean, Float, Integer, String, Text
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator


class EmbeddingVector(TypeDecorator[list[float]]):
    """Uses pgvector.Vector on PostgreSQL and JSON-encoded Text on SQLite/other dialects."""

    impl = Text
    cache_ok = True

    def __init__(self, dim: int = 8) -> None:
        super().__init__()
        self.dim = dim

    def load_dialect_impl(self, dialect: Dialect) -> Any:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(Vector(self.dim))
        return dialect.type_descriptor(Text())

    def process_bind_param(self, value: list[float] | None, dialect: Dialect) -> Any:
        if value is None or dialect.name == "postgresql":
            return value
        return json.dumps(value)

    def process_result_value(self, value: Any, dialect: Dialect) -> list[float] | None:
        if value is None:
            return None
        if isinstance(value, str):
            return [float(x) for x in json.loads(value)]
        return [float(x) for x in value]


class Base(DeclarativeBase):
    pass


class ServiceModel(Base):
    __tablename__ = "services"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    service_name: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    base_url: Mapped[str] = mapped_column(String(255))
    health_endpoint: Mapped[str] = mapped_column(String(128), default="/health")
    latency_threshold_ms: Mapped[float] = mapped_column(Float, default=300.0)
    error_threshold_count: Mapped[int] = mapped_column(Integer, default=3)
    cpu_threshold_pct: Mapped[float] = mapped_column(Float, default=80.0)
    memory_threshold_pct: Mapped[float] = mapped_column(Float, default=85.0)
    queue_threshold: Mapped[int] = mapped_column(Integer, default=20)
    min_replicas: Mapped[int] = mapped_column(Integer, default=1)
    max_replicas: Mapped[int] = mapped_column(Integer, default=5)
    current_replicas: Mapped[int] = mapped_column(Integer, default=1)
    cpu_limit_millicores: Mapped[int] = mapped_column(Integer, default=500)
    memory_limit_mb: Mapped[int] = mapped_column(Integer, default=512)
    scaling_policy: Mapped[str] = mapped_column(String(32), default="dry_run")
    status: Mapped[str] = mapped_column(String(32), default="unknown")
    last_heartbeat_at: Mapped[float | None] = mapped_column(Float, nullable=True)


class TelemetryRollupModel(Base):
    __tablename__ = "telemetry_rollups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    service_name: Mapped[str] = mapped_column(String(64), index=True)
    window_start: Mapped[float] = mapped_column(Float)
    window_end: Mapped[float] = mapped_column(Float)
    total_requests: Mapped[int] = mapped_column(Integer, default=0)
    error_count: Mapped[int] = mapped_column(Integer, default=0)
    avg_latency_ms: Mapped[float] = mapped_column(Float, default=0.0)
    p95_latency_ms: Mapped[float] = mapped_column(Float, default=0.0)
    rps: Mapped[float] = mapped_column(Float, default=0.0)
    cpu_pct: Mapped[float] = mapped_column(Float, default=0.0)
    memory_pct: Mapped[float] = mapped_column(Float, default=0.0)
    queue_depth: Mapped[int] = mapped_column(Integer, default=0)


class IncidentModel(Base):
    __tablename__ = "incidents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    incident_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    service_name: Mapped[str] = mapped_column(String(64), index=True)
    reason: Mapped[str] = mapped_column(String(255))
    metric_value: Mapped[float] = mapped_column(Float)
    threshold: Mapped[float] = mapped_column(Float)
    timestamp: Mapped[float] = mapped_column(Float)
    diagnosis_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    embedding: Mapped[list[float] | None] = mapped_column(EmbeddingVector(8), nullable=True)


class ScalingAuditLogModel(Base):
    __tablename__ = "scaling_audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    action_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    service_name: Mapped[str] = mapped_column(String(64), index=True)
    incident_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    strategy: Mapped[str] = mapped_column(String(32))
    previous_replicas: Mapped[int] = mapped_column(Integer)
    target_replicas: Mapped[int] = mapped_column(Integer)
    previous_cpu_millicores: Mapped[int] = mapped_column(Integer)
    target_cpu_millicores: Mapped[int] = mapped_column(Integer)
    previous_memory_mb: Mapped[int] = mapped_column(Integer)
    target_memory_mb: Mapped[int] = mapped_column(Integer)
    dry_run: Mapped[bool] = mapped_column(Boolean, default=True)
    policy: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(32))
    adapter_name: Mapped[str] = mapped_column(String(64))
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[float] = mapped_column(Float)
