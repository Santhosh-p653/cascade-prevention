import json
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any, TypedDict

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph

from backend.agent.guardrails import ScalingGuardrails
from backend.agent.tools import build_scaling_tools
from backend.diagnostics import DiagnosticEngine

if TYPE_CHECKING:
    from backend.services import ControlPlaneService


class AgentState(TypedDict, total=False):
    incident_id: str
    service_name: str
    incident: dict[str, Any]
    health: dict[str, Any]
    snapshot: dict[str, Any]
    headroom: dict[str, Any]
    diagnosis_summary: str
    decision: dict[str, Any]
    guardrail_result: dict[str, Any]
    plan: dict[str, Any]


WORKFLOW_STAGES = (
    "observe",
    "diagnose",
    "estimate_headroom",
    "decide_scaling",
    "verify_guardrails",
    "emit_plan",
)


class ScalingAgentWorkflow:
    """LangGraph workflow for incident diagnosis and Horizontal vs. Vertical scaling decisions."""

    def __init__(
        self,
        control_plane: "ControlPlaneService",
        guardrails: ScalingGuardrails | None = None,
        llm: BaseChatModel | None = None,
    ) -> None:
        self.control_plane = control_plane
        self.guardrails = guardrails or ScalingGuardrails()
        self.llm = llm
        tools = build_scaling_tools(control_plane, self.guardrails)
        self._tools = {t.name: t for t in tools}
        self._graph = self._build_graph()

    async def _llm_text(self, system_prompt: str, user_prompt: str, fallback: str) -> str:
        if self.llm is None:
            return fallback
        response = await self.llm.ainvoke(
            [SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)]
        )
        content = response.content
        return content if isinstance(content, str) else str(content)

    def _build_graph(self) -> Any:
        graph = StateGraph(AgentState)

        async def observe(state: AgentState) -> dict[str, Any]:
            service_name = state["service_name"]
            health = json.loads(
                self._tools["check_service_health"].invoke({"service_name": service_name})
            )
            snapshot = json.loads(
                self._tools["get_resource_snapshot"].invoke(
                    {"service_name": service_name, "window_seconds": 60}
                )
            )
            return {"health": health, "snapshot": snapshot}

        async def diagnose(state: AgentState) -> dict[str, Any]:
            incident_obj = self.control_plane.get_incident(state["incident_id"])
            metrics = self.control_plane.get_metrics(state["service_name"])
            baseline = DiagnosticEngine.diagnose(incident_obj, metrics)
            fallback_summary = baseline["root_cause_hypothesis"]
            summary = await self._llm_text(
                system_prompt=(
                    "You are a concise Site Reliability Engineer diagnosing a service incident."
                ),
                user_prompt=json.dumps(
                    {
                        "incident": state["incident"],
                        "health": state["health"],
                        "snapshot": state["snapshot"],
                    }
                ),
                fallback=fallback_summary,
            )
            return {"diagnosis_summary": summary}

        async def estimate_headroom(state: AgentState) -> dict[str, Any]:
            snapshot = state["snapshot"]
            latest_res = snapshot.get("latest_resources") or {}
            observed_rps = float(latest_res.get("rps") or snapshot.get("rps") or 0.0)
            target_rps = round(observed_rps * 1.25, 2) if observed_rps > 0 else 100.0
            headroom = json.loads(
                self._tools["estimate_resource_headroom"].invoke(
                    {"service_name": state["service_name"], "target_rps": target_rps}
                )
            )
            return {"headroom": headroom}

        async def decide_scaling(state: AgentState) -> dict[str, Any]:
            headroom = state["headroom"]
            strategy = headroom["recommended_strategy"]
            target_replicas = headroom["recommended_replicas"]
            cpu_millicores = headroom["recommended_cpu_millicores"]
            memory_mb = headroom["recommended_memory_mb"]

            fallback_rationale = (
                f"Selected '{strategy}' scaling for '{state['service_name']}' "
                f"(replicas={target_replicas}, cpu={cpu_millicores}m, memory={memory_mb}Mi)."
            )
            rationale = await self._llm_text(
                system_prompt=(
                    "Explain whether Horizontal or Vertical scaling fits best given headroom "
                    "metrics."
                ),
                user_prompt=json.dumps(
                    {
                        "diagnosis": state["diagnosis_summary"],
                        "headroom": headroom,
                    }
                ),
                fallback=fallback_rationale,
            )
            return {
                "decision": {
                    "strategy": strategy,
                    "target_replicas": target_replicas,
                    "cpu_millicores": cpu_millicores,
                    "memory_mb": memory_mb,
                    "rationale": rationale,
                }
            }

        async def verify_guardrails(state: AgentState) -> dict[str, Any]:
            decision = state["decision"]
            checked = json.loads(
                self._tools["propose_scaling_action"].invoke(
                    {
                        "service_name": state["service_name"],
                        "strategy": decision["strategy"],
                        "target_replicas": decision["target_replicas"],
                        "cpu_millicores": decision["cpu_millicores"],
                        "memory_mb": decision["memory_mb"],
                        "dry_run": True,
                    }
                )
            )
            return {"guardrail_result": checked}

        async def emit_plan(state: AgentState) -> dict[str, Any]:
            plan = {
                "incident_id": state["incident_id"],
                "service_name": state["service_name"],
                "diagnosis_summary": state["diagnosis_summary"],
                "headroom": state["headroom"],
                "decision": state["decision"],
                "guardrail_result": state["guardrail_result"],
            }
            return {"plan": plan}

        graph.add_node("observe", observe)
        graph.add_node("diagnose", diagnose)
        graph.add_node("estimate_headroom", estimate_headroom)
        graph.add_node("decide_scaling", decide_scaling)
        graph.add_node("verify_guardrails", verify_guardrails)
        graph.add_node("emit_plan", emit_plan)

        graph.add_edge(START, "observe")
        graph.add_edge("observe", "diagnose")
        graph.add_edge("diagnose", "estimate_headroom")
        graph.add_edge("estimate_headroom", "decide_scaling")
        graph.add_edge("decide_scaling", "verify_guardrails")
        graph.add_edge("verify_guardrails", "emit_plan")
        graph.add_edge("emit_plan", END)

        return graph.compile()

    def _initial_state(self, incident_id: str) -> AgentState:
        incident = self.control_plane.get_incident(incident_id)
        return {
            "incident_id": incident.incident_id,
            "service_name": incident.service_name,
            "incident": incident.model_dump(),
        }

    async def run(self, incident_id: str) -> AgentState:
        initial = self._initial_state(incident_id)
        return await self._graph.ainvoke(initial)

    async def stream(self, incident_id: str) -> AsyncIterator[dict[str, Any]]:
        initial = self._initial_state(incident_id)
        async for chunk in self._graph.astream(initial, stream_mode="updates"):
            for stage, payload in chunk.items():
                yield {"stage": stage, **payload}
