"""Import detail Excel: NEW green, CHANGED yellow old->new,
IDENTICAL grey, legend EN/MY (Zenn 2026-12-26)."""

from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import PatternFill

NEW_FILL = PatternFill("solid", fgColor="C6EFCE")
CHANGED_FILL = PatternFill("solid", fgColor="FFEB9C")
IDENTICAL_FILL = PatternFill("solid", fgColor="D9D9D9")


def build_detail_workbook(classification: dict, incoming: dict) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Import Detail"
    sheet.append(["Legend: Green = New data | Yellow = Changed (old -> new) | Grey = Already filled"])
    sheet.append(["အရောင်: အစိမ်း = အသစ် | အဝါ = ပြောင်းထား (အဟောင်း -> အသစ်) | မီးခိုး = ဖြည့်ပြီးသား"])
    sheet.append(["Email", "Field", "Value"])
    changed = {(c["email"], c["field"]): c for c in classification.get("changed", [])}
    for email, fields in incoming.items():
        for field, value in fields.items():
            key = (email, field)
            if key in changed:
                row = sheet.append([email, field, f"{changed[key]['old']} -> {changed[key]['new']}"])
                fill = CHANGED_FILL
            elif email in classification.get("new", []):
                sheet.append([email, field, value])
                fill = NEW_FILL
            else:
                sheet.append([email, field, value])
                fill = IDENTICAL_FILL
            for cell in sheet[sheet.max_row]:
                cell.fill = fill
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()
