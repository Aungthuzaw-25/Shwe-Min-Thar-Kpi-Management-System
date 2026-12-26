from io import BytesIO

from openpyxl import load_workbook

from app.modules.kpi.upload_detail_excel import build_detail_workbook


def test_detail_colors():
    classification = {
        "new": ["b@x"], "identical": ["c@x"],
        "changed": [{"email": "a@x", "field": "Absent", "old": 1, "new": 2}],
    }
    incoming = {"a@x": {"Absent": 2}, "b@x": {"Absent": 0}, "c@x": {"Absent": 1}}
    data = build_detail_workbook(classification, incoming)
    sheet = load_workbook(BytesIO(data)).active
    fills = {sheet.cell(r, 1).value: sheet.cell(r, 1).fill.fgColor.rgb for r in range(4, 7)}
    assert fills["a@x"].endswith("FFEB9C")
    assert fills["b@x"].endswith("C6EFCE")
    assert fills["c@x"].endswith("D9D9D9")
