import time

from pydantic import BaseModel, Field

from backend.schemas import ServiceResponse

VALID_STRATEGIES = frozenset({"horizontal", "vertical", "hybrid", "none"})


class GuardrailResult(BaseModel):
    """Result of deterministic safety validation for a scaling proposal."""

    approved: bool
    reason: str
    service_name: str
    strategy: str
    target_replicas: int
    cpu_millicores: int
    memory_mb: int
    dry_run: bool = True
    adjustments: list[str] = Field(default_factory=list)


class ScalingGuardrails:
    """Deterministic safety bounds and cooldown checks for AI scaling proposals."""

    def __init__(
        self,
        cooldown_seconds: float = 60.0,
        min_cpu_millicores: int = 50,
        max_cpu_millicores: int = 4000,
        min_memory_mb: int = 64,
        max_memory_mb: int = 8192,
    ) -> None:
        self.cooldown_seconds = cooldown_seconds
        self.min_cpu_millicores = min_cpu_millicores
        self.max_cpu_millicores = max_cpu_millicores
        self.min_memory_mb = min_memory_mb
        self.max_memory_mb = max_memory_mb
        self._last_action_at: dict[str, float] = {}

    def record_action(self, service_name: str, now: float | None = None) -> None:
        self._last_action_at[service_name] = now if now is not None else time.time()

    def clear(self) -> None:
        self._last_action_at.clear()

    def validate_proposal(
        self,
        service: ServiceResponse,
        strategy: str,
        target_replicas: int,
        cpu_millicores: int,
        memory_mb: int,
        dry_run: bool = True,
        now: float | None = None,
    ) -> GuardrailResult:
        current_time = now if now is not None else time.time()
        normalized_strategy = strategy.lower().strip()
        if normalized_strategy not in VALID_STRATEGIES:
            return GuardrailResult(
                approved=False,
                reason=f"Unsupported scaling strategy '{strategy}'",
                service_name=service.service_name,
                strategy=normalized_strategy,
                target_replicas=service.current_replicas,
                cpu_millicores=service.cpu_limit_millicores,
                memory_mb=service.memory_limit_mb,
                dry_run=dry_run,
            )

        last_at = self._last_action_at.get(service.service_name)
        if (
            normalized_strategy != "none"
            and last_at is not None
            and (current_time - last_at) < self.cooldown_seconds
        ):
            remaining = round(self.cooldown_seconds - (current_time - last_at), 1)
            return GuardrailResult(
                approved=False,
                reason=(
                    f"Scaling cooldown active for '{service.service_name}' "
                    f"({remaining}s remaining)"
                ),
                service_name=service.service_name,
                strategy=normalized_strategy,
                target_replicas=service.current_replicas,
                cpu_millicores=service.cpu_limit_millicores,
                memory_mb=service.memory_limit_mb,
                dry_run=dry_run,
            )

        adjustments: list[str] = []

        clamped_replicas = max(service.min_replicas, min(service.max_replicas, target_replicas))
        if clamped_replicas != target_replicas:
            adjustments.append(
                f"Clamped target_replicas from {target_replicas} to {clamped_replicas} "
                f"(bounds [{service.min_replicas}, {service.max_replicas}])"
            )

        clamped_cpu = max(self.min_cpu_millicores, min(self.max_cpu_millicores, cpu_millicores))
        if clamped_cpu != cpu_millicores:
            adjustments.append(
                f"Clamped cpu_millicores from {cpu_millicores} to {clamped_cpu} "
                f"(bounds [{self.min_cpu_millicores}, {self.max_cpu_millicores}])"
            )

        clamped_mem = max(self.min_memory_mb, min(self.max_memory_mb, memory_mb))
        if clamped_mem != memory_mb:
            adjustments.append(
                f"Clamped memory_mb from {memory_mb} to {clamped_mem} "
                f"(bounds [{self.min_memory_mb}, {self.max_memory_mb}])"
            )

        return GuardrailResult(
            approved=True,
            reason="Proposal satisfies replica, CPU, memory, and cooldown guardrails",
            service_name=service.service_name,
            strategy=normalized_strategy,
            target_replicas=clamped_replicas,
            cpu_millicores=clamped_cpu,
            memory_mb=clamped_mem,
            dry_run=dry_run,
            adjustments=adjustments,
        )
