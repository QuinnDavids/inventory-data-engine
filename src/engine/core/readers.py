"""Bronze readers: one per file format. Each turns a file into raw rows, every value kept as text.

Nothing is interpreted here: no header detection, no date or money parsing, no dropping of
blank, title or total rows. Every physical row is returned with its locator:

  xlsx / xls      sheet = worksheet name,  row = 1-based worksheet row
  csv / txt       sheet = "",              row = 1-based line number the record starts on
  docx            sheet = "table<N>",      row = 1-based row in that table
                  sheet = "paragraphs",    row = 1-based position among the document's paragraphs
                                           (non-empty ones only; titles often carry the date)
  pdf             sheet = "page<N>",       row = 1-based row in that page's table(s)

Text conventions: Excel dates become ISO text (a date-typed cell is unambiguous, unlike "03/04/2024");
whole-number floats lose the ".0"; trailing empty cells are trimmed. PDF cells that wrapped onto several
lines are joined with a space.
"""

from __future__ import annotations

import csv
import io
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path
from typing import NamedTuple

READER_VERSION = "1"

CANDIDATE_DELIMITERS = (",", ";", "\t", "|")
ENCODINGS = ("utf-8-sig", "cp1252", "latin-1")


class RawRow(NamedTuple):
    sheet: str
    row: int
    cells: list[str]


@dataclass
class ReadResult:
    format: str
    rows: list[RawRow] = field(default_factory=list)
    encoding: str | None = None
    delimiter: str | None = None

    @property
    def sheets(self) -> list[str]:
        return list(dict.fromkeys(r.sheet for r in self.rows))


class UnsupportedFormat(Exception):
    pass


def to_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() and abs(value) < 1e15 else repr(value)
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == time(0, 0) else value.isoformat(sep=" ")
    if isinstance(value, date | time):
        return value.isoformat()
    return str(value)


def _trim(cells: list[str]) -> list[str]:
    n = len(cells)
    while n and cells[n - 1] == "":
        n -= 1
    return cells[:n]


# ---------------------------------------------------------------- spreadsheets


def read_xlsx(path: Path) -> ReadResult:
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=False, data_only=True)
    out = ReadResult("xlsx")
    try:
        for ws in wb.worksheets:
            for r, values in enumerate(ws.iter_rows(min_row=1, max_row=ws.max_row, values_only=True), 1):
                out.rows.append(RawRow(ws.title, r, _trim([to_text(v) for v in values])))
    finally:
        wb.close()
    return out


def read_xls(path: Path) -> ReadResult:
    import xlrd

    book = xlrd.open_workbook(str(path))
    out = ReadResult("xls")
    for sheet in book.sheets():
        for r in range(sheet.nrows):
            cells = []
            for cell in sheet.row(r):
                if cell.ctype == xlrd.XL_CELL_DATE:
                    cells.append(to_text(xlrd.xldate.xldate_as_datetime(cell.value, book.datemode)))
                elif cell.ctype == xlrd.XL_CELL_ERROR:
                    cells.append(xlrd.error_text_from_code.get(cell.value, "#ERR"))
                elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                    cells.append(to_text(bool(cell.value)))
                elif cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    cells.append("")
                else:
                    cells.append(to_text(cell.value))
            out.rows.append(RawRow(sheet.name, r + 1, _trim(cells)))
    return out


# ---------------------------------------------------------------- delimited text


def decode_text(data: bytes) -> tuple[str, str]:
    """Strict UTF-8 (with or without BOM) first, then Windows-1252, then Latin-1 which never fails."""
    for enc in ENCODINGS:
        try:
            return data.decode(enc), enc
        except UnicodeDecodeError:
            continue
    raise AssertionError("latin-1 decodes every byte")  # pragma: no cover


def sniff_delimiter(text: str, sample_lines: int = 200) -> str:
    """Pick the delimiter whose field count is most consistent across lines.

    Score = (lines sharing the most common field count above 1) x (that field count - 1), so a
    title line with no delimiter does not matter and a comma inside one column does not win.
    """
    lines = [ln for ln in text.splitlines()[:sample_lines] if ln.strip()]
    best, best_score = ",", 0
    for d in CANDIDATE_DELIMITERS:
        counts = [len(rec) for rec in csv.reader(lines, delimiter=d)]
        wide = Counter(n for n in counts if n > 1)
        if not wide:
            continue
        n, freq = wide.most_common(1)[0]
        score = freq * (n - 1)
        if score > best_score:
            best, best_score = d, score
    return best


def read_delimited(path: Path, fmt: str) -> ReadResult:
    text, encoding = decode_text(path.read_bytes())
    delimiter = sniff_delimiter(text)
    out = ReadResult(fmt, encoding=encoding, delimiter=delimiter)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    prev_line = 0
    for record in reader:
        out.rows.append(RawRow("", prev_line + 1, _trim(record)))
        prev_line = reader.line_num
    return out


# ---------------------------------------------------------------- word and pdf


def read_docx(path: Path) -> ReadResult:
    from docx import Document

    doc = Document(str(path))
    out = ReadResult("docx")
    for i, para in enumerate(doc.paragraphs, 1):
        if para.text.strip():
            out.rows.append(RawRow("paragraphs", i, [para.text]))
    for t, table in enumerate(doc.tables, 1):
        for r, row in enumerate(table.rows, 1):
            out.rows.append(RawRow(f"table{t}", r, _trim([c.text for c in row.cells])))
    return out


def read_pdf(path: Path) -> ReadResult:
    import pdfplumber

    out = ReadResult("pdf")
    with pdfplumber.open(path) as pdf:
        for p, page in enumerate(pdf.pages, 1):
            r = 0
            for table in page.extract_tables():
                for row in table:
                    r += 1
                    cells = [" ".join((c or "").split()) for c in row]
                    out.rows.append(RawRow(f"page{p}", r, _trim(cells)))
    return out


READERS = {
    ".xlsx": read_xlsx,
    ".xlsm": read_xlsx,
    ".xls": read_xls,
    ".csv": lambda p: read_delimited(p, "csv"),
    ".txt": lambda p: read_delimited(p, "txt"),
    ".tsv": lambda p: read_delimited(p, "txt"),
    ".docx": read_docx,
    ".pdf": read_pdf,
}


def read_file(path: Path) -> ReadResult:
    reader = READERS.get(path.suffix.lower())
    if reader is None:
        raise UnsupportedFormat(path.suffix or "(no extension)")
    return reader(path)
