import pytest

from backend.db.repository import OperationalRepository, build_incident_embedding
from backend.db.session import create_db_engine, create_session_factory, init_db
from backend.monitoring import Incident
from backend.schemas import ScalingPolicy, ServiceCreate, ServiceResponse


@pytest.mark.asyncio
async def test_operational_repository_crud_and_similarity():
    engine = create_db_engine("sqlite+aiosqlite:///:memory:")
    await init_db(engine)
    session_factory = create_session_factory(engine)
    repo = OperationalRepository(session_factory)

    svc = ServiceResponse(
        **ServiceCreate(
            service_name="billing-api",
            base_url="http://billing:8000",
            scaling_policy=ScalingPolicy.AUTO_SCALE,
        ).model_dump()
    )
    saved_svc = await repo.upsert_service(svc)
    assert saved_svc.service_name == "billing-api"
    assert saved_svc.scaling_policy == "auto_scale"

    all_svcs = await repo.list_services()
    assert len(all_svcs) == 1

    rollup = await repo.record_rollup(
        service_name="billing-api",
        window_start=100.0,
        window_end=160.0,
        total_requests=250,
        error_count=2,
        avg_latency_ms=42.5,
        p95_latency_ms=110.0,
        rps=4.17,
        cpu_pct=78.0,
        memory_pct=61.0,
        queue_depth=8,
    )
    assert rollup.total_requests == 250
    assert len(await repo.list_rollups("billing-api")) == 1

    # Save 2 incidents: one CPU spike, one memory leak, then query similarity for CPU spike
    cpu_inc = Incident(
        incident_id="INC-CPU-1",
        service_name="billing-api",
        reason="CPU saturation detected",
        metric_value=94.0,
        threshold=80.0,
        timestamp=150.0,
    )
    mem_inc = Incident(
        incident_id="INC-MEM-1",
        service_name="billing-api",
        reason="Memory pressure detected",
        metric_value=92.0,
        threshold=85.0,
        timestamp=155.0,
    )
    await repo.save_incident(
        cpu_inc,
        diagnosis_summary="CPU saturation under load",
        embedding=build_incident_embedding(
            reason=cpu_inc.reason,
            metric_value=94.0,
            threshold=80.0,
            cpu_pct=94.0,
            memory_pct=50.0,
            rps=200.0,
        ),
    )
    await repo.save_incident(
        mem_inc,
        diagnosis_summary="Memory leak detected",
        embedding=build_incident_embedding(
            reason=mem_inc.reason,
            metric_value=92.0,
            threshold=85.0,
            cpu_pct=35.0,
            memory_pct=92.0,
            rps=40.0,
        ),
    )

    query_vec = build_incident_embedding(
        reason="CPU saturation detected",
        metric_value=91.0,
        threshold=80.0,
        cpu_pct=91.0,
        memory_pct=48.0,
        rps=190.0,
    )
    similar = await repo.find_similar_incidents(query_vec, limit=2)
    assert len(similar) == 2
    assert similar[0]["incident_id"] == "INC-CPU-1"
    assert similar[0]["similarity"] >= similar[1]["similarity"]

    audit = await repo.record_scaling_audit(
        action_id="ACT-1",
        service_name="billing-api",
        incident_id="INC-CPU-1",
        strategy="horizontal",
        previous_replicas=1,
        target_replicas=3,
        previous_cpu_millicores=500,
        target_cpu_millicores=500,
        previous_memory_mb=512,
        target_memory_mb=512,
        dry_run=False,
        policy="auto_scale",
        status="applied",
        adapter_name="simulator",
        message="Scaled billing-api replicas 1 -> 3",
    )
    assert audit.action_id == "ACT-1"
    audits = await repo.list_scaling_audits("billing-api")
    assert len(audits) == 1

    await engine.dispose()
