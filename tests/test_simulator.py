import pytest
from fastapi import HTTPException

from backend.simulator import SIMULATION_MODES, ServiceSimulator


@pytest.mark.asyncio
async def test_simulator_all_modes_and_profiles():
    assert len(SIMULATION_MODES) == 8

    for mode in ("healthy", "slow", "traffic_spike", "cpu_saturation", "memory_leak"):
        result, profile = await ServiceSimulator.simulate_scenario(
            mode=mode,
            replicas=2,
            cpu_limit_millicores=500,
            memory_limit_mb=512,
        )
        assert "status" in result
        assert 0.0 <= profile["cpu_pct"] <= 100.0
        assert 0.0 <= profile["memory_pct"] <= 100.0

    with pytest.raises(TimeoutError):
        await ServiceSimulator.mock_call("timeout")

    with pytest.raises(HTTPException) as exc_info:
        await ServiceSimulator.mock_call("downstream_down")
    assert exc_info.value.status_code == 503


def test_simulator_rejects_unknown_mode():
    with pytest.raises(ValueError, match="Unknown simulation mode"):
        ServiceSimulator.build_resource_profile("unknown_mode")


@pytest.mark.asyncio
async def test_simulator_mock_call_rejects_unknown_mode():
    with pytest.raises(ValueError, match="Unknown simulation mode"):
        await ServiceSimulator.mock_call("unknown_mode")
