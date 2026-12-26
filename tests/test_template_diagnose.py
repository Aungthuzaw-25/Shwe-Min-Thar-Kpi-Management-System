import inspect

from app.modules.kpi.upload_router import export_kpi_template


def test_diagnosis_names_employee_targeting():
    source = inspect.getsource(export_kpi_template)
    assert "none match:" in source
    assert "position=" in source
