"""Professional format of the downloadable KPI template.

The parse contract is unchanged (sheet ``KPI_Data``, headers in row 1,
same column order/names) — these tests pin the LOOK: header fill/font,
grey metadata zone, banded + number-formatted metric zone, frozen
header, print setup, and the "How to fill" instruction sheet.
"""

from io import BytesIO
from types import SimpleNamespace

from openpyxl import Workbook, load_workbook

from app.modules.kpi.template_style import (
    HOW_TO_FILL_LINES,
    HOW_TO_FILL_SHEET,
    style_template_workbook,
)

HEADERS = (
    "Date",
    "Email",
    "Employee Name",
    "Department",
    "Position",
    "Level",
    "Off Day",
    "Late Arrival",
    "Monthly Sales",
)

ROWS = [
    ("2026-12", "aung.aung@example.test", "Aung Aung", "Sales", "Officer", "L2", None, None, None, None),
    ("2026-12", "hla.hla@example.test", "Hla Hla", "HR", "Officer", "L2", None, None, None, None),
    ("2026-12", "mya.mya@example.test", "Mya Mya", "Operations", "Manager", "L3", None, None, None, None),
]


def _styled_workbook():
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "KPI_Data"
    worksheet.append(list(HEADERS))
    for row in ROWS:
        worksheet.append(list(row))
    style_template_workbook(
        workbook, worksheet, SimpleNamespace(headers=HEADERS)
    )
    return workbook, worksheet


def test_template_header_is_dark_with_bold_white_text():
    _workbook, worksheet = _styled_workbook()
    for column_index in range(1, len(HEADERS) + 1):
        cell = worksheet.cell(row=1, column=column_index)
        assert cell.font.bold is True
        assert cell.font.color.rgb.endswith("FFFFFF")
        assert cell.fill.fgColor.rgb.endswith("1F3864")
        assert cell.border.left.style == "thin"
    assert worksheet.freeze_panes == "A2"
    assert worksheet.auto_filter.ref == worksheet.dimensions


def test_template_metadata_zone_is_grey_and_metrics_are_banded_numbers():
    _workbook, worksheet = _styled_workbook()
    for row_index in range(2, 2 + len(ROWS)):
        for column_index in range(1, 8):
            assert worksheet.cell(
                row=row_index, column=column_index
            ).fill.fgColor.rgb.endswith("D9D9D9")
        for column_index in (8, 9):
            cell = worksheet.cell(row=row_index, column=column_index)
            assert cell.number_format == "#,##0.00"
            assert cell.border.left.style == "thin"
        if row_index % 2 == 0:
            assert worksheet.cell(row=row_index, column=8).fill.fgColor.rgb.endswith(
                "EAF0F7"
            )
        else:
            assert worksheet.cell(row=row_index, column=8).fill.patternType is None


def test_template_widths_fit_content_within_bounds():
    _workbook, worksheet = _styled_workbook()
    for column_index in range(1, len(HEADERS) + 1):
        width = worksheet.column_dimensions[
            worksheet.cell(row=1, column=column_index).column_letter
        ].width
        assert 14 <= width <= 42
    # The Email column fits its longest address, not just the header.
    assert worksheet.column_dimensions["B"].width > len("Email") + 4


def test_template_print_setup_is_landscape_fit_to_width():
    _workbook, worksheet = _styled_workbook()
    assert worksheet.page_setup.orientation == "landscape"
    assert worksheet.page_setup.fitToWidth == 1
    assert worksheet.page_setup.fitToHeight == 0
    assert worksheet.sheet_properties.pageSetUpPr.fitToPage is True
    # openpyxl normalises the "1:1" assignment to "$1:$1" on read-back.
    assert worksheet.print_title_rows == "$1:$1"


def test_template_how_to_fill_sheet_lists_the_three_data_kinds():
    workbook, worksheet = _styled_workbook()
    assert workbook.sheetnames == ["KPI_Data", HOW_TO_FILL_SHEET]
    assert worksheet.title == "KPI_Data"
    how_to = workbook[HOW_TO_FILL_SHEET]
    assert how_to["A1"].value == "How to fill this template"
    text = " ".join(
        str(cell.value or "")
        for row in how_to.iter_rows()
        for cell in row
    )
    for line in HOW_TO_FILL_LINES:
        assert line in text
    assert "Do not change the headers" in text
    assert "Download alone does nothing" in text
    assert not worksheet.merged_cells.ranges
    assert worksheet.data_validations.dataValidation  # metric >=0 hint (Zenn)


def test_template_styling_survives_save_and_reload_with_values_intact():
    workbook, worksheet = _styled_workbook()
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    reloaded = load_workbook(BytesIO(output.getvalue()), data_only=False)
    assert reloaded.sheetnames == ["KPI_Data", HOW_TO_FILL_SHEET]
    sheet = reloaded["KPI_Data"]
    assert [cell.value for cell in sheet[1]] == list(HEADERS)
    assert [cell.value for cell in sheet[2]][:len(ROWS[0])] == list(ROWS[0])[:8] or [cell.value for cell in sheet[2]] == list(ROWS[0])[:-1]
    assert sheet["A1"].font.bold is True
    assert sheet["A1"].fill.fgColor.rgb.endswith("1F3864")
    reloaded.close()
