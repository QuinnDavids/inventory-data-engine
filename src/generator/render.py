"""Turn row lists into real files, and log what every physical row is.

Row locators (shared with the engine's bronze layer):
  xlsx / xls      sheet = worksheet name, row = 1-based worksheet row
  csv / txt       sheet = "",             row = 1-based line number
  docx            sheet = "table1",       row = 1-based row in the table
  pdf             sheet = "page<N>",      row = 1-based row in that page's table
"""

from __future__ import annotations

import csv
import os
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path

FIXED_DT = datetime(2026, 1, 1)
_ZIP_DT = (2026, 1, 1, 0, 0, 0)


@dataclass
class RowLog:
    business_id: str
    rows: list[dict] = field(default_factory=list)

    def add(
        self,
        rel_path: str,
        sheet: str,
        row: int,
        kind: str,
        reason: str = "",
        table: str = "",
        ids: str = "",
        written_item: str = "",
    ) -> None:
        self.rows.append(
            {
                "business_id": self.business_id,
                "rel_path": rel_path,
                "sheet": sheet,
                "row": row,
                "kind": kind,
                "reason": reason,
                "target_table": table,
                "target_ids": ids,
                "written_item": written_item,
            }
        )


@dataclass
class SheetBuilder:
    log: RowLog
    rel_path: str
    sheet: str
    name: str = ""
    rows: list[list] = field(default_factory=list)
    kinds: list[str] = field(default_factory=list)
    merges: list[tuple[int, int, int]] = field(default_factory=list)

    def add(
        self,
        cells: list,
        kind: str,
        reason: str = "",
        table: str = "",
        ids: str = "",
        written_item: str = "",
        merge_to: int = 0,
    ) -> int:
        self.rows.append(cells)
        self.kinds.append(reason if kind == "skip" else kind)
        n = len(self.rows)
        if merge_to > 1:
            self.merges.append((n, 1, merge_to))
        self.log.add(self.rel_path, self.sheet, n, kind, reason, table, ids, written_item)
        return n


def normalize_zip(path: Path) -> None:
    with zipfile.ZipFile(path) as z:
        entries = [(i.filename, z.read(i.filename)) for i in z.infolist()]
    tmp = path.with_name(path.name + ".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries:
            if name == "docProps/core.xml":
                data = re.sub(
                    rb"(<dcterms:(created|modified)\b[^>]*>)[^<]*(</dcterms:\2>)",
                    rb"\g<1>2026-01-01T00:00:00Z\g<3>",
                    data,
                )
            info = zipfile.ZipInfo(name, date_time=_ZIP_DT)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 0
            info.external_attr = 0
            z.writestr(info, data)
    os.replace(tmp, path)


def set_mtime(path: Path, d: date) -> None:
    ts = datetime.combine(d, time(18, 0)).timestamp()
    os.utime(path, (ts, ts))


def render_xlsx(path: Path, sheets: list[SheetBuilder]) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    wb.remove(wb.active)
    wb.properties.creator = "user"
    wb.properties.created = FIXED_DT
    wb.properties.modified = FIXED_DT
    bold = Font(bold=True)
    for sb in sheets:
        ws = wb.create_sheet(sb.name or sb.sheet)
        width = max((len(r) for r in sb.rows), default=1)
        for col in range(1, width + 1):
            ws.column_dimensions[chr(64 + col)].width = 30 if col == 2 else 16
        for r, (row, kind) in enumerate(zip(sb.rows, sb.kinds, strict=True), 1):
            for c, v in enumerate(row, 1):
                if v is None or v == "":
                    continue
                cell = ws.cell(row=r, column=c, value=v)
                if isinstance(v, datetime):
                    cell.number_format = "dd/mm/yyyy"
                if kind in ("header", "title", "total"):
                    cell.font = bold
        for r, c1, c2 in sb.merges:
            ws.merge_cells(start_row=r, start_column=c1, end_row=r, end_column=c2)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    normalize_zip(path)


def render_xls(path: Path, sheets: list[SheetBuilder]) -> None:
    import xlwt

    wb = xlwt.Workbook(encoding="utf-8")
    date_style = xlwt.easyxf(num_format_str="DD/MM/YYYY")
    bold = xlwt.easyxf("font: bold on")
    for sb in sheets:
        ws = wb.add_sheet(sb.name or sb.sheet)
        merged = {r: (c1, c2) for r, c1, c2 in sb.merges}
        for r, (row, kind) in enumerate(zip(sb.rows, sb.kinds, strict=True)):
            if r + 1 in merged:
                c1, c2 = merged[r + 1]
                ws.write_merge(r, r, c1 - 1, c2 - 1, row[0], bold)
                continue
            for c, v in enumerate(row):
                if v is None or v == "":
                    continue
                if isinstance(v, datetime):
                    ws.write(r, c, v, date_style)
                elif kind in ("header", "total"):
                    ws.write(r, c, v, bold)
                else:
                    ws.write(r, c, v)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(path))


def render_delimited(path: Path, sb: SheetBuilder, delimiter: str, encoding: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding=encoding, errors="replace") as f:
        w = csv.writer(f, delimiter=delimiter, lineterminator="\r\n")
        for row in sb.rows:
            w.writerow(["" if v is None else str(v) for v in row])


def render_docx(path: Path, title_lines: list[str], sb: SheetBuilder) -> None:
    from docx import Document

    doc = Document()
    for i, line in enumerate(title_lines):
        if i == 0:
            doc.add_heading(line, level=1)
        else:
            doc.add_paragraph(line)
    ncols = max(len(r) for r in sb.rows)
    table = doc.add_table(rows=len(sb.rows), cols=ncols)
    table.style = "Table Grid"
    for r, row in enumerate(sb.rows):
        cells = table.rows[r].cells
        for c, v in enumerate(row):
            cells[c].text = "" if v is None else str(v)
    doc.core_properties.author = "user"
    doc.core_properties.created = FIXED_DT
    doc.core_properties.modified = FIXED_DT
    doc.core_properties.last_modified_by = "user"
    doc.core_properties.revision = 1
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))
    normalize_zip(path)


def render_pdf(
    path: Path, title_lines: list[str], pages: list[SheetBuilder], col_widths: tuple[int, ...]
) -> None:
    from fpdf import FPDF

    pdf = FPDF(orientation="L", format="A4")
    pdf.set_creation_date(FIXED_DT)
    pdf.set_auto_page_break(False)
    n = len(pages)
    for i, sb in enumerate(pages, 1):
        pdf.add_page()
        if i == 1:
            pdf.set_font("Helvetica", "B", 13)
            pdf.cell(0, 8, title_lines[0], new_x="LMARGIN", new_y="NEXT")
            pdf.set_font("Helvetica", size=9)
            for line in title_lines[1:]:
                pdf.cell(0, 6, line, new_x="LMARGIN", new_y="NEXT")
            pdf.ln(3)
        pdf.set_font("Helvetica", size=8)
        with pdf.table(
            col_widths=col_widths,
            line_height=5,
            text_align="LEFT",
            first_row_as_headings=True,
            repeat_headings=0,
        ) as table:
            for row in sb.rows:
                tr = table.row()
                for v in row:
                    tr.cell("" if v is None else str(v))
        pdf.set_y(-14)
        pdf.set_font("Helvetica", "I", 8)
        pdf.cell(0, 6, f"Page {i} of {n}", align="C")
    path.parent.mkdir(parents=True, exist_ok=True)
    pdf.output(str(path))
