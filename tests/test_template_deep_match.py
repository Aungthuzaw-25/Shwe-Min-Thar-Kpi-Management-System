from types import SimpleNamespace
from uuid import uuid4

from app.modules.kpi.engine import EmploymentSnapshot, _fill_missing_from_live


def test_partial_snapshot_filled_from_live():
    dept = uuid4()
    user = SimpleNamespace(
        position_id=uuid4(),
        position=SimpleNamespace(name="Cashier", is_active=True,
                                 is_deleted=False, department_id=dept),
        user_departments=[SimpleNamespace(department_id=dept,
                                          user_level="L2", is_deleted=False)],
    )
    snapshot = EmploymentSnapshot(None, None, None, None, None)
    filled = _fill_missing_from_live(snapshot, user)
    assert filled.department_id == dept
    assert filled.user_level == "L2"
    assert filled.position_name == "Cashier"
