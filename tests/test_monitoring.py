from backend.monitoring import TelemetryStore


def test_telemetry_recording():
    store = TelemetryStore()
    store.record_request("payment-service", "/charge", 200, 45.0)

    summary = store.get_metrics_summary()
    assert summary["total_requests"] == 1
    assert summary["error_count"] == 0
    assert summary["avg_latency_ms"] == 45.0

def test_latency_threshold_incident():
    store = TelemetryStore(latency_threshold_ms=200.0)
    store.record_request("inventory-service", "/query", 200, 250.0)

    incidents = store.get_incidents()
    assert len(incidents) == 1
    assert "Latency" in incidents[0].reason
    assert incidents[0].metric_value == 250.0

def test_error_threshold_incident():
    store = TelemetryStore(error_threshold_count=2)
    store.record_request("auth-service", "/token", 503, 10.0)
    assert len(store.get_incidents()) == 0

    store.record_request("auth-service", "/token", 503, 12.0)
    incidents = store.get_incidents()
    assert len(incidents) == 1
    assert "Downstream error cascade" in incidents[0].reason


def test_resource_saturation_and_per_service_metrics():
    store = TelemetryStore(latency_threshold_ms=300.0, error_threshold_count=3)
    store.record_request("svc-a", "/work", 200, 50.0)
    store.record_request("svc-a", "/work", 200, 150.0)
    store.record_request("svc-b", "/work", 500, 20.0)

    a_metrics = store.get_metrics_summary(service="svc-a")
    assert a_metrics["total_requests"] == 2
    assert a_metrics["error_count"] == 0
    assert a_metrics["avg_latency_ms"] == 100.0
    assert a_metrics["p95_latency_ms"] >= 140.0

    new_incidents = store.record_resource_snapshot(
        service="svc-a",
        cpu_pct=91.0,
        memory_pct=88.0,
        active_connections=120,
        rps=250.0,
        queue_depth=35,
        cpu_threshold_pct=80.0,
        memory_threshold_pct=85.0,
        queue_threshold=20,
    )
    assert len(new_incidents) == 3
    reasons = {inc.reason for inc in new_incidents}
    assert "CPU saturation detected" in reasons
    assert "Memory pressure detected" in reasons
    assert "Traffic spike / queue buildup detected" in reasons

    a_metrics_after = store.get_metrics_summary(service="svc-a")
    assert a_metrics_after["latest_resources"]["cpu_pct"] == 91.0
    assert "rps" in a_metrics_after
    assert a_metrics_after["rps"] > 0.0

    empty_metrics = store.get_metrics_summary(service="empty-svc")
    assert empty_metrics["total_requests"] == 0
    assert empty_metrics["rps"] == 0.0
    assert store._percentile([], 95.0) == 0.0
