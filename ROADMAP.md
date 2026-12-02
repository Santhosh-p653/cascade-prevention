# Project Roadmap: Pluggable AI-Assisted Timeout Cascade Prevention & Auto-Scaling Layer

## Vision
Build a universal, pluggable resilience and auto-scaling layer that wraps any application or microservice to:
1. Continuously monitor service health, request latency/errors, and resource utilization (CPU, memory, concurrency, RPS).
2. Protect applications deterministically during traffic spikes using circuit breakers, timeouts, and fallbacks (without blocking the hot request path on an LLM).
3. Estimate required resource headroom and reason over **Horizontal Scaling** (adding replicas) vs. **Vertical Scaling** (increasing CPU/memory limits) using **LangChain tools** and **LangGraph** agents.
4. Deploy easily as a zero-code **sidecar proxy plugin** or lightweight middleware SDK for any service.

---

## Architecture Overview

```text
  [ Incoming Traffic ]
           │
           ▼
┌──────────────────────────────┐      Telemetry / Health / Stats
│  Plugin Layer (Sidecar/SDK)  │──────────────────────────────────┐
│  - Circuit Breaker           │                                  │
│  - Active Health Probes      │                                  ▼
│  - Timeout & Fallback        │                      ┌───────────────────────┐
└──────────┬───────────────────┘                      │  Control Plane API    │
           │                                          │  (FastAPI v1 + SSE)   │
           ▼                                          └───────────┬───────────┘
┌──────────────────────────────┐                                  │
│     Target Application       │        ┌─────────────────────────┼─────────────────────────┐
│ (Any Language / Container)   │        ▼                         ▼                         ▼
└──────────────────────────────┘ ┌──────────────┐      ┌────────────────────┐     ┌──────────────────┐
                                 │  Service     │      │ LangGraph +        │     │ Scaling Adapter  │
                                 │  Registry &  │      │ LangChain Tools    │     │ (Simulator /     │
                                 │  Telemetry   │      │ (H vs V Reasoning) │     │  Docker / K8s)   │
                                 └──────────────┘      └────────────────────┘     └──────────────────┘
```

---

## Phased Implementation Plan

### Phase 1 — Multi-Service Registry & Resource Telemetry (Foundation)
* **Goal:** Move beyond a single hardcoded `order-service` and latency-only checks.
* **Deliverables:**
  * Versioned `/api/v1` service registry (`POST /api/v1/services`, `GET /api/v1/services`, `GET /api/v1/services/{service_name}`, `POST /api/v1/services/{service_name}/heartbeat`) with health-check configuration, latency/error/resource thresholds, and min/max replica & CPU/RAM bounds.
  * Multi-service `TelemetryStore` tracking per-service requests, p95 latency, RPS, error rates, and resource snapshots (CPU %, memory %, active connections/queue depth).
  * Resource-aware anomaly detection (`Latency`, `Error Cascade`, `CPU Saturation`, `Memory Pressure`, `Traffic Spike`).
  * Enhanced `ServiceSimulator` supporting high-traffic and resource-pressure scenarios (`healthy`, `slow`, `timeout`, `error`, `traffic_spike`, `cpu_saturation`, `memory_leak`, `downstream_down`).
  * Preserve backward compatibility with existing `/health`, `/simulate`, `/metrics`, `/incidents`, `/circuit-breaker`, and `/diagnostics/{incident_id}` endpoints.
* **Verification:** TDD unit & API integration tests with >= 85% coverage.

### Phase 2 — Universal Plugin Layer (Sidecar Proxy + Middleware SDK)
* **Goal:** Allow *any* external service to be wrapped and monitored without rewriting application code.
* **Deliverables:**
  * Configurable **Sidecar Proxy** container (`proxy/`) built on FastAPI + `httpx` sitting in front of any `TARGET_SERVICE_URL`.
  * Automatic active `/health` probing, per-service `CircuitBreaker`, timeout enforcement, fallback response handling, and telemetry forwarding to the Control Plane.
  * Optional lightweight Python ASGI/FastAPI middleware SDK for in-process instrumentation.
  * Sample target service in `docker-compose.yml` routed through the sidecar plugin.
* **Verification:** Integration tests proving circuit-breaking, fallback responses, health tracking, and telemetry forwarding against a mock upstream service.

### Phase 3 — LangChain Tools & LangGraph Scaling Agent
* **Goal:** Replace static heuristic diagnostics with an observable, tool-using agent that calculates capacity headroom and decides between Horizontal vs. Vertical scaling.
* **Deliverables:**
  * LangChain `@tool` implementations:
    * `check_service_health(service_name)`
    * `get_resource_snapshot(service_name, window_seconds)`
    * `estimate_resource_headroom(service_name, target_rps)`
    * `propose_scaling_action(service_name, strategy, target_replicas, cpu_millicores, memory_mb, dry_run)`
  * LangGraph agent workflow (`Observe -> Diagnose -> Estimate Headroom -> Decide Horizontal vs. Vertical -> Verify Guardrails -> Emit Plan`) streamed via Server-Sent Events (`GET /api/v1/agent/stream/{incident_id}`).
  * Deterministic safety guardrails (cooldowns, min/max replica caps, CPU/memory bounds).
* **Verification:** Deterministic pytest suite using `FakeListChatModel` and mock tool fixtures (no live LLM calls in tests).

### Phase 4 — Scaling Execution Adapter & PostgreSQL/pgvector Persistence
* **Goal:** Persist operational state and execute (or dry-run) scaling decisions safely.
* **Deliverables:**
  * PostgreSQL 16 + `pgvector` schema via async SQLAlchemy 2.0 for services, telemetry rollups, incidents, and scaling audit logs (plus historical incident similarity search).
  * `ScalingAdapter` interface with:
    * `SimulatorScalingAdapter` (applies replica/CPU/RAM changes to simulated services so recovery can be verified end-to-end).
    * `DockerScalingAdapter` (scales containers / updates resource limits via Docker API).
  * `dry_run` vs. `auto_scale` approval policy per service.
* **Verification:** Repository and adapter tests against test DB/mocked Docker client.

### Phase 5 — Multi-Service Dashboard & CI/CD Hardening
* **Goal:** Full operational visibility and automated quality gates.
* **Deliverables:**
  * Next.js dashboard updates: Multi-Service Health Matrix, CPU/RAM/RPS resource cards, live SSE LangChain Agent Reasoning panel, Horizontal vs. Vertical recommendation card, and Approve/Apply scaling actions.
  * GitHub Actions CI pipeline running Ruff, Mypy, ESLint, `pytest --cov-fail-under=85`, and Docker image builds.
