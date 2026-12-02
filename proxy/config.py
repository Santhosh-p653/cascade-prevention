import os

from pydantic import Field

from sdk.client import PluginConfig


class ProxySettings(PluginConfig):
    """Configuration for the configurable Sidecar Proxy."""

    target_service_url: str = Field(default="http://localhost:8001", min_length=1)
    health_probe_interval_seconds: float = Field(default=5.0, gt=0)

    @classmethod
    def from_env(cls, service_name: str | None = None) -> "ProxySettings":
        """Load sidecar proxy configuration from environment variables."""
        base = PluginConfig.from_env(service_name=service_name)
        target_url = os.getenv("TARGET_SERVICE_URL", base.base_url)
        return cls(
            **base.model_dump(),
            target_service_url=target_url.rstrip("/"),
            health_probe_interval_seconds=float(os.getenv("HEALTH_PROBE_INTERVAL_SECONDS", "5.0")),
        )
