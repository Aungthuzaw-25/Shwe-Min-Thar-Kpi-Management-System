from app.modules.kpi.upload_router import _finite_number


def test_myanmar_digits_in_upload():
    assert _finite_number("၅") == 5.0
    assert _finite_number("၁၂.၅") == 12.5
    assert _finite_number("abc") is None
