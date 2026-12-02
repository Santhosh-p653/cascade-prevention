import json
import time

import pytest
from httpx import ASGITransport, AsyncClient
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from backend.agent.graph import ScalingAgentWorkflow
from backend.agent.guardrails import ScalingGuardrails
from backend.agent.tools import build_scaling_tools
from backend.main import app, reset_state
from backend.services import control_plane


@pytest.fixture(autouse=True)
def clean_state():
    reset_state()
    yield
    reset_state()


def test_guardrails_enforce_bounds_and_cooldown():
    svc = control_plane.get_service("order-service")
    guardrails = ScalingGuardrails(cooldown_seconds=60.0)

    # Clamps replicas to [min_replicas, max_replicas] and CPU/memory to safe bounds
    checked = guardrails.validate_proposal(
        service=svc,
        strategy="horizontal",
        target_replicas=12,
        cpu_millicores=10000,
        memory_mb=65536,
    )
    assert checked.approved is True
    assert checked.target_replicas == svc.max_replicas
    assert checked.cpu_millicores == guardrails.max_cpu_millicores
    assert checked.memory_mb == guardrails.max_memory_mb
    assert len(checked.adjustments) == 3

    # Cooldown blocks immediate second proposal
    guardrails.record_action("order-service", now=time.time())
    blocked = guardrails.validate_proposal(
        service=svc,
        strategy="horizontal",
        target_replicas=2,
        cpu_millicores=500,
        memory_mb=512,
    )
    assert blocked.approved is False
    assert "cooldown" in blocked.reason.lower()


@pytest.mark.asyncio
async def test_langchain_tools_observe_headroom_and_propose():
    await control_plane.simulate_service("order-service", mode="traffic_spike")

    guardrails = ScalingGuardrails(cooldown_seconds=60.0)
    tools = {t.name: t for t in build_scaling_tools(control_plane, guardrails)}
    assert set(tools) == {
        "check_service_health",
        "get_resource_snapshot",
        "estimate_resource_headroom",
        "propose_scaling_action",
    }

    health = json.loads(tools["check_service_health"].invoke({"service_name": "order-service"}))
    assert health["service_name"] == "order-service"
    assert health["incident_count"] >= 1

    snap = json.loads(
        tools["get_resource_snapshot"].invoke(
            {"service_name": "order-service", "window_seconds": 60}
        )
    )
    assert snap["latest_resources"]["cpu_pct"] > 80.0

    headroom = json.loads(
        tools["estimate_resource_headroom"].invoke(
            {"service_name": "order-service", "target_rps": 300.0}
        )
    )
    assert headroom["recommended_strategy"] == "horizontal"
    assert headroom["recommended_replicas"] > 1

    proposal = json.loads(
        tools["propose_scaling_action"].invoke(
            {
                "service_name": "order-service",
                "strategy": "horizontal",
                "target_replicas": 3,
                "cpu_millicores": 500,
                "memory_mb": 512,
                "dry_run": True,
            }
        )
    )
    assert proposal["approved"] is True
    assert proposal["target_replicas"] == 3
    assert proposal["dry_run"] is True


@pytest.mark.asyncio
async def test_langgraph_workflow_horizontal_vs_vertical_with_fake_llm():
    # Horizontal scaling scenario (traffic_spike)
    await control_plane.simulate_service("order-service", mode="traffic_spike")
    spike_inc = [
        i
        for i in control_plane.get_incidents("order-service")
        if "CPU" in i.reason or "Traffic" in i.reason
    ][0]

    fake_llm = FakeListChatModel(
        responses=[
            "Observed high CPU and request queue buildup on order-service under traffic spike.",
            "Recommend horizontal scaling to add replicas and distribute RPS load safely.",
        ]
    )
    workflow = ScalingAgentWorkflow(control_plane=control_plane, llm=fake_llm)
    result = await workflow.run(spike_inc.incident_id)

    assert result["decision"]["strategy"] == "horizontal"
    assert result["decision"]["target_replicas"] > 1
    assert result["guardrail_result"]["approved"] is True
    assert "Observed high CPU" in result["diagnosis_summary"]

    # Vertical scaling scenario (memory_leak on separate service)
    reset_state()
    await control_plane.simulate_service("order-service", mode="memory_leak")
    mem_inc = [i for i in control_plane.get_incidents("order-service") if "Memory" in i.reason][0]

    fake_llm_mem = FakeListChatModel(
        responses=[
            "Memory pressure detected above threshold while CPU remains moderate.",
            "Recommend vertical scaling to increase container memory limit.",
        ]
    )
    workflow_mem = ScalingAgentWorkflow(control_plane=control_plane, llm=fake_llm_mem)
    mem_result = await workflow_mem.run(mem_inc.incident_id)

    assert mem_result["decision"]["strategy"] == "vertical"
    assert mem_result["decision"]["memory_mb"] > 512
    assert mem_result["guardrail_result"]["approved"] is True


@pytest.mark.asyncio
async def test_agent_sse_stream_endpoint_and_404():
    await control_plane.simulate_service("order-service", mode="cpu_saturation")
    inc_id = control_plane.get_incidents("order-service")[0].incident_id

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        missing = await client.get("/api/v1/agent/stream/INC-MISSING")
        assert missing.status_code == 404
        assert missing.headers["content-type"].startswith("application/problem+json")

        async with client.stream("GET", f"/api/v1/agent/stream/{inc_id}") as resp:
            assert resp.status_code == 200
            assert resp.headers["content-type"].startswith("text/event-stream")
            body = (await resp.aread()).decode("utf-8")

        events = []
        for line in body.splitlines():
            if line.startswith("data: "):
                events.append(json.loads(line[len("data: ") :]))

        stages = [ev.get("stage") for ev in events if "stage" in ev]
        assert stages == [
            "observe",
            "diagnose",
            "estimate_headroom",
            "decide_scaling",
            "verify_guardrails",
            "emit_plan",
        ]
        final_plan = events[-1]["plan"]
        assert final_plan["incident_id"] == inc_id
        assert final_plan["guardrail_result"]["approved"] is True
