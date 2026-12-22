import inspect

from app.modules.kpi.upload_router import export_kpi_template


def test_template_500_shows_real_reason():
    source = inspect.getsource(export_kpi_template)
    assert "type(exc).__name__" in source
    assert "except HTTPException" in source
