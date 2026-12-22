from datetime import date
from types import SimpleNamespace
from uuid import uuid4

from app.modules.kpi.engine import _row_effective_date, _row_sort_key


def test_created_at_none():
    row = SimpleNamespace(effective_from=None, created_at=None, id=uuid4())
    assert _row_effective_date(row) == date.min
    assert _row_sort_key(row)[0] == date.min
