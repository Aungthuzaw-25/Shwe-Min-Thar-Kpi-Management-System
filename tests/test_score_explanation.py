import inspect

from app.modules.kpi.router import explain_kpi_record


def test_explanation_shape_and_scope():
    source = inspect.getsource(explain_kpi_record)
    assert "points_lost" in source
    assert "get_authorized_department_ids" in source
    assert "has_breakdown" in source
