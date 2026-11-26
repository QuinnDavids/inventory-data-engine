"""Excel styling and table helpers shared by every report (domain-agnostic).

One look for every workbook: navy header row, frozen under the header, filters on, amounts in naira, dates as
`31 Dec 2025`. Nothing here knows what a product or a movement is.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.hyperlink import Hyperlink
from openpyxl.worksheet.properties import PageSetupProperties
from openpyxl.worksheet.worksheet import Worksheet

NAIRA = '"₦"#,##0.00;[Red]-"₦"#,##0.00'
DATE = "dd mmm yyyy"
QTY_WHOLE = "#,##0;[Red]-#,##0"
QTY_PART = "#,##0.00;[Red]-#,##0.00"
DECIMAL = "#,##0.0"
COUNT = "#,##0"

NAVY = "1F3A5F"
GREY = "595959"
LIGHT_GREY = "F2F2F2"
RED_FILL = PatternFill("solid", fgColor="F8D7DA")
AMBER_FILL = PatternFill("solid", fgColor="FFF2CC")
GREEN_FILL = PatternFill("solid", fgColor="E2F0D9")
HEADER_FILL = PatternFill("solid", fgColor=NAVY)
CARD_FILL = PatternFill("solid", fgColor=LIGHT_GREY)
THIN = Side(style="thin", color="BFBFBF")
TITLE_FONT = Font(name="Calibri", size=16, bold=True, color=NAVY)
NOTE_FONT = Font(name="Calibri", size=10, italic=True, color=GREY)
HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
BOLD = Font(name="Calibri", size=11, bold=True)
LINK_FONT = Font(name="Calibri", size=11, color="0563C1", underline="single")


@dataclass(frozen=True)
class Column:
    header: str
    fmt: str | None = None
    width: float | None = None
    wrap: bool = False
    align: str | None = None  # left / center / right; numbers default to right, text to left


def quantity_formats(values: Sequence[Any]) -> str:
    """One format for a whole column: decimals only when some quantity in it is a fraction."""
    return QTY_PART if any(v is not None and float(v) != int(float(v)) for v in values) else QTY_WHOLE


def _note_height(text: str, width_chars: float) -> float:
    lines = sum(max(1, -(-len(part) // max(int(width_chars), 20))) for part in text.split("\n"))
    return 15.0 * lines + 2


def write_title(ws: Worksheet, title: str, note: str | None, width_cols: int) -> int:
    """Title in row 1 and a plain-words note in row 2. Returns the next free row (4)."""
    ws.cell(row=1, column=1, value=title).font = TITLE_FONT
    ws.row_dimensions[1].height = 24
    if note:
        ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=max(width_cols, 1))
        c = ws.cell(row=2, column=1, value=note)
        c.font = NOTE_FONT
        c.alignment = Alignment(wrap_text=True, vertical="top")
        ws.row_dimensions[2].height = _note_height(note, 20 * max(width_cols, 4))
    return 4


def write_table(
    ws: Worksheet,
    columns: Sequence[Column],
    rows: Sequence[Sequence[Any]],
    start_row: int,
    *,
    fills: Sequence[PatternFill | None] | None = None,
    totals: dict[int, Any] | None = None,
    empty_message: str = "Nothing to show.",
    freeze: bool = True,
    filters: bool = True,
) -> int:
    """Header, rows (optionally one fill per row) and a totals row. Returns the next free row.

    `totals` maps a column index (0-based) to its total; the first column carries the word Total.
    With no rows the sheet shows `empty_message` instead of an empty table.
    """
    if not rows:
        c = ws.cell(row=start_row, column=1, value=empty_message)
        c.font = Font(name="Calibri", size=12, color=GREY)
        _set_widths(ws, columns, rows)
        return start_row + 2
    for i, col in enumerate(columns, start=1):
        c = ws.cell(row=start_row, column=i, value=col.header)
        c.font = HEADER_FONT
        c.fill = HEADER_FILL
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[start_row].height = 32
    for r, row in enumerate(rows, start=start_row + 1):
        fill = fills[r - start_row - 1] if fills else None
        for i, (col, value) in enumerate(zip(columns, row, strict=True), start=1):
            if isinstance(value, datetime):
                value = value.date()
            c = ws.cell(row=r, column=i, value=value)
            if col.fmt:
                c.number_format = col.fmt
            numeric = isinstance(value, (int, float)) and not isinstance(value, bool)
            horizontal = col.align or ("right" if numeric or isinstance(value, date) else "left")
            c.alignment = Alignment(horizontal=horizontal, vertical="top", wrap_text=col.wrap)
            if fill is not None:
                c.fill = fill
    end = start_row + len(rows)
    if filters:
        ws.auto_filter.ref = f"A{start_row}:{get_column_letter(len(columns))}{end}"
    if freeze:
        ws.freeze_panes = ws.cell(row=start_row + 1, column=1)
    _set_widths(ws, columns, rows)
    next_row = end + 1
    if totals:
        top = Border(top=Side(style="medium", color=NAVY))
        for i, col in enumerate(columns):
            c = ws.cell(row=next_row, column=i + 1)
            c.border = top
            c.font = BOLD
            if i == 0:
                c.value = "Total"
            if i in totals:
                c.value = totals[i]
                if col.fmt:
                    c.number_format = col.fmt
                c.alignment = Alignment(horizontal="right")
        next_row += 1
    ws.print_title_rows = f"{start_row}:{start_row}"
    return next_row + 1


def _set_widths(ws: Worksheet, columns: Sequence[Column], rows: Sequence[Sequence[Any]]) -> None:
    for i, col in enumerate(columns):
        if col.width:
            width = col.width
        else:
            longest = max([len(col.header)] + [len(str(r[i])) for r in rows[:300] if r[i] is not None])
            width = min(max(longest + 2, 12), 60)
        ws.column_dimensions[get_column_letter(i + 1)].width = width


def finish_sheet(ws: Worksheet, *, tab_color: str | None = None, landscape: bool = True) -> None:
    """Print setup (fit to one page wide) and the tab colour."""
    ws.page_setup.orientation = "landscape" if landscape else "portrait"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    ws.oddFooter.center.text = "Page &P of &N"
    if tab_color:
        ws.sheet_properties.tabColor = tab_color


def link_to_sheet(cell, sheet_name: str) -> None:
    cell.hyperlink = Hyperlink(ref=cell.coordinate, location=f"'{sheet_name}'!A1")
    cell.font = LINK_FONT
