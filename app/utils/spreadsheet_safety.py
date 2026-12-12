"""Spreadsheet download safety: neutralise CSV/Excel formula injection.

A value a spreadsheet app would run as a formula when the file is
opened — one starting, after optional leading whitespace, with
``= + - @ | %`` — is prefixed with a single quote. Excel/Sheets then
treat the cell as plain text and do not display the quote. Employee
names and emails are user-controlled (anyone can set a ``=...`` name
via PATCH /profile), so every user-controlled cell in a generated
download must pass through here. Non-strings pass through untouched.
"""


_SPREADSHEET_FORMULA_LEADERS = ("=", "+", "-", "@", "|", "%")


def safe_spreadsheet_value(value):
    """Return *value* safe to write into a .xlsx cell or CSV field."""
    if not isinstance(value, str):
        return value
    if value.lstrip()[:1] in _SPREADSHEET_FORMULA_LEADERS:
        return "'" + value
    return value
