"""Professional styling for the downloadable KPI import template.

The parse contract lives in ``upload_contract`` / ``upload_router`` and
is untouched by this module: the ``KPI_Data`` sheet keeps its name, the
header row stays row 1, and the column order and names come from the
header contract. This module only changes how the workbook LOOKS
(fonts, fills, borders, widths, print setup) and adds a second
"How to fill" instruction sheet, which the upload parser ignores
(it only reads the ``KPI_Data`` sheet, values only).
"""

from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from app.modules.kpi.upload_contract import EMPLOYEE_HEADERS

HEADER_FILL = PatternFill("solid", fgColor="1F3864")
HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
HEADER_ALIGNMENT = Alignment(horizontal="center", vertical="center", wrap_text=True)
METADATA_FILL = PatternFill("solid", fgColor="D9D9D9")
BAND_FILL = PatternFill("solid", fgColor="EAF0F7")
THIN_SIDE = Side(style="thin", color="BFBFBF")
THIN_BORDER = Border(
    left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=THIN_SIDE
)
METRIC_NUMBER_FORMAT = "#,##0.00"
MIN_COLUMN_WIDTH = 14
MAX_COLUMN_WIDTH = 42
HOW_TO_FILL_SHEET = "How to fill"

HOW_TO_FILL_LINES = (
    "1. Attendance — for each employee, enter the attendance counts in the rule columns.",
    "2. Targets — enter the ACTUAL achieved value in TARGET columns.",
    "   The target itself is stored in the system — never type it here.",
    "3. Discipline — enter deduction counts in the rule columns.",
    "Level comes from the system — editing it in Excel does not change the score.",
    "Off Day: mark only actual holidays in their own month (e.g. Jan 2 in the January template). A substitute working Sunday is a normal working day — do not mark it as Off Day.",
    "ပိတ်ရက်: တကယ့်ပိတ်ရက်ကိုသာ ၎င်း၏လတွင် မှတ်ပါ (ဥပမာ Jan 2 ကို January template တွင်)။ အစားထိုး ဆင်းရသော တနင်္ဂနွေသည် ပုံမှန်အလုပ်ရက်ဖြစ်သည် — ပိတ်ရက်အဖြစ် မမှတ်ပါနှင့်။",
    "Do not change the headers (row 1 of the KPI_Data sheet) or the sheet name.",
    "Download alone does nothing — re-upload the filled file with Upload & Calculate to calculate.",
)


def _fit_column_widths(worksheet, headers) -> None:
    """Fit each column to its longest content (header or cell value)."""
    for column_index, header in enumerate(headers, start=1):
        longest = len(str(header))
        for row in worksheet.iter_rows(
            min_row=2,
            max_row=worksheet.max_row,
            min_col=column_index,
            max_col=column_index,
        ):
            for cell in row:
                if cell.value is not None:
                    longest = max(longest, len(str(cell.value)))
        width = min(max(longest + 2, MIN_COLUMN_WIDTH), MAX_COLUMN_WIDTH)
        worksheet.column_dimensions[get_column_letter(column_index)].width = width


def _style_data_sheet(worksheet, contract) -> None:
    """Style the KPI_Data sheet: header, metadata/data zones, print."""
    metadata_count = len(EMPLOYEE_HEADERS)
    max_row = worksheet.max_row
    max_col = len(contract.headers)
    for column_index, header in enumerate(contract.headers, start=1):
        header_cell = worksheet.cell(row=1, column=column_index)
        header_cell.fill = HEADER_FILL
        header_cell.font = HEADER_FONT
        header_cell.alignment = HEADER_ALIGNMENT
        header_cell.border = THIN_BORDER
        for row_index in range(2, max_row + 1):
            cell = worksheet.cell(row=row_index, column=column_index)
            cell.border = THIN_BORDER
            if column_index <= metadata_count:
                # Pre-filled / system data — light grey, same every row.
                cell.fill = METADATA_FILL
            else:
                # Fill-in area: white, with a very light band on even
                # rows, and a number format for the values.
                cell.number_format = METRIC_NUMBER_FORMAT
                if row_index % 2 == 0:
                    cell.fill = BAND_FILL
    worksheet.row_dimensions[1].height = 36
    worksheet.freeze_panes = "A2"
    worksheet.auto_filter.ref = worksheet.dimensions
    _fit_column_widths(worksheet, contract.headers)
    worksheet.page_setup.paperSize = worksheet.PAPERSIZE_A4
    worksheet.page_setup.orientation = "landscape"
    worksheet.page_setup.fitToWidth = 1
    worksheet.page_setup.fitToHeight = 0
    worksheet.sheet_properties.pageSetUpPr.fitToPage = True
    worksheet.print_title_rows = "1:1"
    # Data validation hint: metric cells are numbers >= 0.
    from openpyxl.worksheet.datavalidation import DataValidation

    if max_col > metadata_count and max_row >= 2:
        validation = DataValidation(
            type="decimal", operator="greaterThanOrEqual", formula1="0",
            allow_blank=True, showErrorMessage=True,
            errorTitle="Number required",
            error="Enter a number 0 or greater.",
            promptTitle="KPI value",
            prompt="Enter a number 0 or greater.",
            showDropDown=False,
        )
        worksheet.add_data_validation(validation)
        validation.add(
            f"{get_column_letter(metadata_count + 1)}2:"
            f"{get_column_letter(max_col)}{max_row}"
        )
    worksheet.sheet_properties.tabColor = "1F3864"


def _add_how_to_fill_sheet(workbook) -> None:
    """Second sheet: short English instructions for filling the file."""
    sheet = workbook.create_sheet(HOW_TO_FILL_SHEET)
    title = sheet.cell(row=1, column=1, value="How to fill this template")
    title.font = Font(name="Calibri", size=14, bold=True, color="1F3864")
    for offset, line in enumerate(HOW_TO_FILL_LINES):
        cell = sheet.cell(row=3 + offset, column=1, value=line)
        cell.alignment = Alignment(wrap_text=True, vertical="top")
    sheet.column_dimensions["A"].width = 120
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.sheet_properties.tabColor = "808080"


def style_template_workbook(workbook, worksheet, contract) -> None:
    """Apply the professional format to a freshly built template.

    ``worksheet`` is the ``KPI_Data`` sheet (headers in row 1, one row
    per employee, metric cells blank); ``contract`` is the header
    contract the workbook was built from.
    """
    _style_data_sheet(worksheet, contract)
    _add_how_to_fill_sheet(workbook)
