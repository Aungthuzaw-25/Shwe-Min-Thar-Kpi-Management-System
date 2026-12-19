import inspect

from app.modules.kpi.assignment_schemas import KPIAssignmentCreate
from app.modules.kpi.assignment_service import assign_kpi_to_user


def test_replace_flag_defaults_false():
    assert KPIAssignmentCreate.model_fields["replace"].default is False


def test_friendly_conflict_and_replace_paths_exist():
    source = inspect.getsource(assign_kpi_to_user)
    assert "status_code=409" in source
    assert "existing_assignment_id" in source
    assert "uq_kpi_assignment_one_per_user_period" in source
