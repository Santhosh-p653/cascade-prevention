
from backend.diagnostics import DiagnosticEngine
from backend.monitoring import Incident


def test_diagnostics_latency_branch():
    inc = Incident(
        incident_id="INC-LAT-1",
        service_name="order-service",
        reason="Latency threshold exceeded",
        metric_value=450.0,
        threshold=300.0,
        timestamp=1000.0,
    )
    diag = DiagnosticEngine.diagnose(inc, {"error_rate": 0.0})
    assert diag["incident_id"] == "INC-LAT-1"
    assert "450.0ms" in diag["root_cause_hypothesis"]
    assert "circuit breaker" in diag["suggested_mitigation"].lower()


def test_diagnostics_cpu_and_traffic_branches():
    cpu_inc = Incident(
        incident_id="INC-CPU-1",
        service_name="order-service",
        reason="CPU saturation detected",
        metric_value=95.0,
        threshold=80.0,
        timestamp=1000.0,
    )
    cpu_diag = DiagnosticEngine.diagnose(cpu_inc, {"error_rate": 2.0})
    assert "horizontal scaling" in cpu_diag["suggested_mitigation"].lower()

    trf_inc = Incident(
        incident_id="INC-TRF-1",
        service_name="order-service",
        reason="Traffic spike / queue buildup detected",
        metric_value=45.0,
        threshold=20.0,
        timestamp=1000.0,
    )
    trf_diag = DiagnosticEngine.diagnose(trf_inc, {"error_rate": 1.0})
    assert "resource saturation" in trf_diag["root_cause_hypothesis"].lower()


def test_diagnostics_memory_branch():
    mem_inc = Incident(
        incident_id="INC-MEM-1",
        service_name="order-service",
        reason="Memory pressure detected",
        metric_value=92.0,
        threshold=85.0,
        timestamp=1000.0,
    )
    diag = DiagnosticEngine.diagnose(mem_inc, {"error_rate": 0.0})
    assert "vertical scaling" in diag["suggested_mitigation"].lower()
    assert "92.0%" in diag["root_cause_hypothesis"]


def test_diagnostics_error_cascade_branch():
    err_inc = Incident(
        incident_id="INC-ERR-1",
        service_name="order-service",
        reason="Downstream error cascade detected",
        metric_value=3.0,
        threshold=3.0,
        timestamp=1000.0,
    )
    diag = DiagnosticEngine.diagnose(err_inc, {"error_rate": 75.0})
    assert "75.0%" in diag["root_cause_hypothesis"]
    assert "fallback" in diag["suggested_mitigation"].lower()
