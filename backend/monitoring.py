import math
import time
from typing import Any

from pydantic import BaseModel

from backend.schemas import ResourceSnapshot


class TelemetryRecord(BaseModel):
    service_name: str
    endpoint: str
    status_code: int
    duration_ms: float
    timestamp: float


class Incident(BaseModel):
    incident_id: str
    service_name: str
    reason: str
    metric_value: float
    threshold: float
    timestamp: float


class TelemetryStore:
    """Stores per-service request telemetry, resource snapshots, and detected incidents."""

    def __init__(
        self,
        latency_threshold_ms: float = 300.0,
        error_threshold_count: int = 3,
        cpu_threshold_pct: float = 80.0,
        memory_threshold_pct: float = 85.0,
        queue_threshold: int = 20,
    ):
        self.records: list[TelemetryRecord] = []
        self.resource_snapshots: dict[str, list[ResourceSnapshot]] = {}
        self.incidents: list[Incident] = []
        self.latency_threshold_ms = latency_threshold_ms
        self.error_threshold_count = error_threshold_count
        self.cpu_threshold_pct = cpu_threshold_pct
        self.memory_threshold_pct = memory_threshold_pct
        self.queue_threshold = queue_threshold
        self._consecutive_errors: dict[str, int] = {}

    def record_request(
        self,
        service: str,
        endpoint: str,
        status_code: int,
        duration_ms: float,
        latency_threshold_ms: float | None = None,
        error_threshold_count: int | None = None,
    ) -> list[Incident]:
        now = time.time()
        record = TelemetryRecord(
            service_name=service,
            endpoint=endpoint,
            status_code=status_code,
            duration_ms=duration_ms,
            timestamp=now,
        )
        self.records.append(record)
        return self._evaluate_anomalies(
            record,
            latency_threshold_ms=(
                latency_threshold_ms
                if latency_threshold_ms is not None
                else self.latency_threshold_ms
            ),
            error_threshold_count=(
                error_threshold_count
                if error_threshold_count is not None
                else self.error_threshold_count
            ),
        )

    def _append_incident(
        self,
        prefix: str,
        service_name: str,
        reason: str,
        metric_value: float,
        threshold: float,
        timestamp: float,
    ) -> Incident:
        incident = Incident(
            incident_id=f"{prefix}-{len(self.incidents) + 1}",
            service_name=service_name,
            reason=reason,
            metric_value=round(metric_value, 2),
            threshold=threshold,
            timestamp=timestamp,
        )
        self.incidents.append(incident)
        return incident

    def _evaluate_anomalies(
        self,
        record: TelemetryRecord,
        latency_threshold_ms: float,
        error_threshold_count: int,
    ) -> list[Incident]:
        created: list[Incident] = []

        if record.duration_ms > latency_threshold_ms:
            created.append(
                self._append_incident(
                    "INC-LAT",
                    record.service_name,
                    "Latency threshold exceeded",
                    record.duration_ms,
                    latency_threshold_ms,
                    record.timestamp,
                )
            )

        if record.status_code >= 500:
            count = self._consecutive_errors.get(record.service_name, 0) + 1
            self._consecutive_errors[record.service_name] = count
            if count >= error_threshold_count:
                created.append(
                    self._append_incident(
                        "INC-ERR",
                        record.service_name,
                        "Downstream error cascade detected",
                        float(count),
                        float(error_threshold_count),
                        record.timestamp,
                    )
                )
                self._consecutive_errors[record.service_name] = 0
        else:
            self._consecutive_errors[record.service_name] = 0

        return created

    def record_resource_snapshot(
        self,
        service: str,
        cpu_pct: float,
        memory_pct: float,
        active_connections: int = 0,
        rps: float = 0.0,
        queue_depth: int = 0,
        cpu_threshold_pct: float | None = None,
        memory_threshold_pct: float | None = None,
        queue_threshold: int | None = None,
    ) -> list[Incident]:
        now = time.time()
        snapshot = ResourceSnapshot(
            service_name=service,
            cpu_pct=cpu_pct,
            memory_pct=memory_pct,
            active_connections=active_connections,
            rps=rps,
            queue_depth=queue_depth,
            timestamp=now,
        )
        self.resource_snapshots.setdefault(service, []).append(snapshot)

        cpu_limit = cpu_threshold_pct if cpu_threshold_pct is not None else self.cpu_threshold_pct
        mem_limit = (
            memory_threshold_pct if memory_threshold_pct is not None else self.memory_threshold_pct
        )
        q_limit = queue_threshold if queue_threshold is not None else self.queue_threshold

        created: list[Incident] = []
        if cpu_pct >= cpu_limit:
            created.append(
                self._append_incident(
                    "INC-CPU",
                    service,
                    "CPU saturation detected",
                    cpu_pct,
                    cpu_limit,
                    now,
                )
            )
        if memory_pct >= mem_limit:
            created.append(
                self._append_incident(
                    "INC-MEM",
                    service,
                    "Memory pressure detected",
                    memory_pct,
                    mem_limit,
                    now,
                )
            )
        if queue_depth >= q_limit:
            created.append(
                self._append_incident(
                    "INC-TRF",
                    service,
                    "Traffic spike / queue buildup detected",
                    float(queue_depth),
                    float(q_limit),
                    now,
                )
            )
        return created

    def get_latest_resource_snapshot(self, service: str) -> ResourceSnapshot | None:
        snaps = self.resource_snapshots.get(service)
        return snaps[-1] if snaps else None

    @staticmethod
    def _percentile(values: list[float], pct: float) -> float:
        if not values:
            return 0.0
        sorted_vals = sorted(values)
        idx = max(0, math.ceil((pct / 100.0) * len(sorted_vals)) - 1)
        return sorted_vals[idx]

    def get_metrics_summary(self, service: str | None = None) -> dict[str, Any]:
        filtered = (
            [r for r in self.records if r.service_name == service]
            if service is not None
            else self.records
        )
        total = len(filtered)
        latest_res = self.get_latest_resource_snapshot(service) if service else None

        if total == 0:
            summary: dict[str, Any] = {
                "total_requests": 0,
                "avg_latency_ms": 0.0,
                "p95_latency_ms": 0.0,
                "rps": 0.0,
                "error_count": 0,
                "error_rate": 0.0,
                "recent_records": [],
            }
            if service is not None:
                summary["service_name"] = service
                summary["latest_resources"] = latest_res.model_dump() if latest_res else None
            return summary

        now = time.time()
        window_seconds = 60.0
        recent_window = [r for r in filtered if (now - r.timestamp) <= window_seconds]
        if recent_window:
            elapsed = max(1.0, min(window_seconds, now - recent_window[0].timestamp))
            rps = round(len(recent_window) / elapsed, 2)
        else:
            rps = 0.0

        errors = sum(1 for r in filtered if r.status_code >= 400)
        durations = [r.duration_ms for r in filtered]
        avg_latency = sum(durations) / total
        p95_latency = self._percentile(durations, 95.0)

        summary = {
            "total_requests": total,
            "avg_latency_ms": round(avg_latency, 2),
            "p95_latency_ms": round(p95_latency, 2),
            "rps": rps,
            "error_count": errors,
            "error_rate": round((errors / total) * 100, 2),
            "recent_records": [r.model_dump() for r in filtered[-10:]],
        }
        if service is not None:
            summary["service_name"] = service
            summary["latest_resources"] = latest_res.model_dump() if latest_res else None
        return summary

    def get_incidents(self, service: str | None = None) -> list[Incident]:
        if service is None:
            return self.incidents
        return [inc for inc in self.incidents if inc.service_name == service]

    def clear(self) -> None:
        self.records.clear()
        self.resource_snapshots.clear()
        self.incidents.clear()
        self._consecutive_errors.clear()
