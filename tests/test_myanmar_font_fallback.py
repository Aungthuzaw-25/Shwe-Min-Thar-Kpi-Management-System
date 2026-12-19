from pathlib import Path


def test_dashboard_css_has_myanmar_font():
    for name in ("dashboard.css", "design-system.css"):
        css = Path("static/css", name).read_text()
        assert "Noto Sans Myanmar" in css, name
