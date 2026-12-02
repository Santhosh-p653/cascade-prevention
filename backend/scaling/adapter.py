import time
import uuid
from abc import ABC, abstractmethod
from typing import Protocol

from pydantic import BaseModel

from backend.registry import ServiceRegistry
from backend.schemas import ServiceUpdate


class DockerClientProtocol(Protocol):
    """Minimal async interface for scaling containers via a Docker API client."""

    async def scale_service(
        self,
        service_name: str,
        replicas: int,
        cpu_millicores: int,
        memory_mb: int,
    ) -> None: ...


class ScalingRequest(BaseModel):
    """Normalized scaling execution request passed to a ScalingAdapter."""

    service_name: str
    strategy: str
    target_replicas: int
    cpu_millicores: int
    memory_mb: int
    dry_run: bool = True
    incident_id: str | None = None


class ScalingExecutionResult(BaseModel):
    """Audit-ready result returned by a ScalingAdapter."""

    action_id: str
    service_name: str
    strategy: str
    applied: bool
    dry_run: bool
    adapter: str
    previous_replicas: int
    target_replicas: int
    previous_cpu_millicores: int
    target_cpu_millicores: int
    previous_memory_mb: int
    target_memory_mb: int
    message: str
    timestamp: float


class ScalingAdapter(ABC):
    """Interface for executing or dry-running horizontal/vertical scaling decisions."""

    adapter_name: str = "base"

    @abstractmethod
    async def apply_scaling(self, request: ScalingRequest) -> ScalingExecutionResult:
        """Apply (or dry-run) scaling targets for a service."""


class SimulatorScalingAdapter(ScalingAdapter):
    """Applies scaling updates directly to simulated services in ServiceRegistry."""

    adapter_name = "simulator"

    def __init__(self, registry: ServiceRegistry) -> None:
        self.registry = registry

    async def apply_scaling(self, request: ScalingRequest) -> ScalingExecutionResult:
        current = self.registry.get(request.service_name)
        action_id = f"ACT-{uuid.uuid4().hex[:8].upper()}"

        if request.dry_run:
            return ScalingExecutionResult(
                action_id=action_id,
                service_name=request.service_name,
                strategy=request.strategy,
                applied=False,
                dry_run=True,
                adapter=self.adapter_name,
                previous_replicas=current.current_replicas,
                target_replicas=request.target_replicas,
                previous_cpu_millicores=current.cpu_limit_millicores,
                target_cpu_millicores=request.cpu_millicores,
                previous_memory_mb=current.memory_limit_mb,
                target_memory_mb=request.memory_mb,
                message=(
                    f"Dry-run: would scale '{request.service_name}' ({request.strategy}) "
                    f"replicas {current.current_replicas}->{request.target_replicas}, "
                    f"cpu {current.cpu_limit_millicores}->{request.cpu_millicores}m, "
                    f"mem {current.memory_limit_mb}->{request.memory_mb}Mi"
                ),
                timestamp=time.time(),
            )

        self.registry.update(
            request.service_name,
            ServiceUpdate(
                current_replicas=request.target_replicas,
                cpu_limit_millicores=request.cpu_millicores,
                memory_limit_mb=request.memory_mb,
            ),
        )
        return ScalingExecutionResult(
            action_id=action_id,
            service_name=request.service_name,
            strategy=request.strategy,
            applied=True,
            dry_run=False,
            adapter=self.adapter_name,
            previous_replicas=current.current_replicas,
            target_replicas=request.target_replicas,
            previous_cpu_millicores=current.cpu_limit_millicores,
            target_cpu_millicores=request.cpu_millicores,
            previous_memory_mb=current.memory_limit_mb,
            target_memory_mb=request.memory_mb,
            message=(
                f"Applied '{request.strategy}' scaling to '{request.service_name}': "
                f"replicas {current.current_replicas}->{request.target_replicas}, "
                f"cpu {current.cpu_limit_millicores}->{request.cpu_millicores}m, "
                f"mem {current.memory_limit_mb}->{request.memory_mb}Mi"
            ),
            timestamp=time.time(),
        )


class DockerScalingAdapter(ScalingAdapter):
    """Executes container scaling and resource limit updates via an injected Docker client."""

    adapter_name = "docker"

    def __init__(
        self,
        registry: ServiceRegistry,
        docker_client: DockerClientProtocol,
    ) -> None:
        self.registry = registry
        self.docker_client = docker_client

    async def apply_scaling(self, request: ScalingRequest) -> ScalingExecutionResult:
        current = self.registry.get(request.service_name)
        action_id = f"ACT-{uuid.uuid4().hex[:8].upper()}"

        if request.dry_run:
            return ScalingExecutionResult(
                action_id=action_id,
                service_name=request.service_name,
                strategy=request.strategy,
                applied=False,
                dry_run=True,
                adapter=self.adapter_name,
                previous_replicas=current.current_replicas,
                target_replicas=request.target_replicas,
                previous_cpu_millicores=current.cpu_limit_millicores,
                target_cpu_millicores=request.cpu_millicores,
                previous_memory_mb=current.memory_limit_mb,
                target_memory_mb=request.memory_mb,
                message=f"Dry-run (docker): would update '{request.service_name}'",
                timestamp=time.time(),
            )

        await self.docker_client.scale_service(
            service_name=request.service_name,
            replicas=request.target_replicas,
            cpu_millicores=request.cpu_millicores,
            memory_mb=request.memory_mb,
        )
        self.registry.update(
            request.service_name,
            ServiceUpdate(
                current_replicas=request.target_replicas,
                cpu_limit_millicores=request.cpu_millicores,
                memory_limit_mb=request.memory_mb,
            ),
        )
        return ScalingExecutionResult(
            action_id=action_id,
            service_name=request.service_name,
            strategy=request.strategy,
            applied=True,
            dry_run=False,
            adapter=self.adapter_name,
            previous_replicas=current.current_replicas,
            target_replicas=request.target_replicas,
            previous_cpu_millicores=current.cpu_limit_millicores,
            target_cpu_millicores=request.cpu_millicores,
            previous_memory_mb=current.memory_limit_mb,
            target_memory_mb=request.memory_mb,
            message=f"Docker scaled '{request.service_name}' ({request.strategy})",
            timestamp=time.time(),
        )
