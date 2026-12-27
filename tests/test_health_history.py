from app.modules.system.health_history import history, record_snapshot


def test_history_buckets():
    record_snapshot({"components": {"database": {"status": "ok", "latency_ms": 12}}})
    data = history("database", "24h")
    assert data["component"] == "database"
    assert data["buckets"][-1]["status"] == "ok"
