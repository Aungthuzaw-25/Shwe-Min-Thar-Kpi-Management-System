from app.database.seed import ROLE_DEFAULTS


def test_hr_upload_open_by_default():
    assert "kpi.upload" in ROLE_DEFAULTS["HR"]
    assert "report.export" in ROLE_DEFAULTS["HR"]
    assert "kpi.upload" not in ROLE_DEFAULTS["Department User"]
