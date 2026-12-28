from app.modules.system.scheduler_liveness import record_run, scheduler_status, should_notify


def test_liveness_and_notify_throttle():
    record_run("kpi_upload_job_pickup")
    assert scheduler_status()["status"] == "OK"
    assert should_notify("db", "ok") is False
    assert should_notify("db", "fail") is True
    assert should_notify("db", "ok") is False
    assert should_notify("db", "fail") is False  # throttled
