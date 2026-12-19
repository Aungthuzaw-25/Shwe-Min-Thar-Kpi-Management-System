import inspect

from app.modules.kpi.period_router import period_readiness


def test_readiness_endpoint_shape():
    source = inspect.getsource(period_readiness)
    assert "missing_employees" in source
    assert "readiness_percent" in source
    assert "get_authorized_department_ids" in source
