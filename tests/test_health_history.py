from app.modules.system.health_history import clear_snapshots, history, record_snapshot


def test_history_buckets():
    clear_snapshots()
    record_snapshot({"components": {"database": {"status": "ok", "latency_ms": 12}}})
    data = history("database", "24h")
    assert data["component"] == "database"
    assert data["buckets"][-1]["status"] == "ok"


def test_status_change_records_immediately():
    clear_snapshots()
    record_snapshot({"components": {"database": {"status": "ok", "latency_ms": 1}}})
    record_snapshot({"components": {"database": {"status": "fail", "latency_ms": 2}}})
    assert len(history("database", "24h")["buckets"]) == 2
