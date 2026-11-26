"""Excel report: the workbook around a business, whatever its domain.

The domain pack writes the sheets about the business's own numbers (`pack.report_sheets`). This module
adds the
two that prove nothing was lost, which come from the engine's own bookkeeping and read the same for every
domain: "Rows to check" (every flagged row, with the reason in plain words) and "Data health" (every file's
rows: read = used + waiting for a check + left out on purpose).
"""

from __future__ import annotations

import json
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType

import duckdb
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font

from engine.core.registry import Business
from engine.core.xlsx import (
    BOLD,
    COUNT,
    GREEN_FILL,
    GREY,
    RED_FILL,
    Column,
    finish_sheet,
    write_table,
    write_title,
)

SKIP_WORDS = {
    "blank": "blank lines",
    "title": "title lines",
    "header": "column headings",
    "repeated_header": "repeated column headings",
    "total": "total lines",
    "document_text": "document text that is not a record",
    "replaced_by_newer_version": "rows from an older copy of a file",
}
CORE_ISSUE_LABELS = {
    "file_unreadable": "File could not be read",
    "header_unconfirmed": "Not sure which row holds the column headings",
    "sheet_mapping_unconfirmed": "Not sure what the columns mean",
    "no_table_found": "No table found in the sheet",
    "above_header": "Text above the table that may be a record",
    "not_parsed": "Row could not be read",
}
FILE_STATUS_WORDS = {"read": "Read", "replaced": "Replaced by a newer copy"}
SHEET_ROWS_TO_CHECK = "Rows to check"
SHEET_DATA_HEALTH = "Data health"


@dataclass
class Health:
    """What happened to every row read from the business's files (from `ops.reconciliation`)."""

    files: list[dict] = field(default_factory=list)
    skipped: Counter = field(default_factory=Counter)
    flagged: Counter = field(default_factory=Counter)

    @property
    def rows_read(self) -> int:
        return sum(f["rows_read"] for f in self.files)

    @property
    def loaded(self) -> int:
        return sum(f["rows_loaded"] for f in self.files)

    @property
    def rows_flagged(self) -> int:
        return sum(f["rows_flagged"] for f in self.files)

    @property
    def rows_skipped(self) -> int:
        return sum(f["rows_skipped"] for f in self.files)

    @property
    def balanced(self) -> bool:
        return bool(self.files) and all(f["balanced"] for f in self.files)


class ReportError(Exception):
    """The report cannot be made honestly (nothing to report, or the numbers are out of date)."""


def fetch(con: duckdb.DuckDBPyConnection, sql: str, params: list | None = None) -> list[dict]:
    cur = con.execute(sql, params or [])
    names = [d[0] for d in cur.description]
    return [dict(zip(names, row, strict=True)) for row in cur.fetchall()]


def read_health(con: duckdb.DuckDBPyConnection, business_id: str) -> Health:
    health = Health(
        files=fetch(
            con,
            "SELECT rel_path, file_status, rows_read, rows_loaded, rows_flagged, rows_skipped, "
            "skipped_reasons, balanced FROM ops.reconciliation WHERE business_id = ? ORDER BY rel_path",
            [business_id],
        )
    )
    for f in health.files:
        for reason, n in json.loads(f["skipped_reasons"] or "{}").items():
            health.skipped[reason] += n
    for r in fetch(
        con,
        "SELECT reasons[1] AS code, count(*) AS n FROM ops.review_queue WHERE business_id = ? GROUP BY ALL",
        [business_id],
    ):
        health.flagged[r["code"]] += r["n"]
    return health


def words(code: str, table: dict[str, str]) -> str:
    return table.get(code) or code.replace("_", " ").capitalize()


def plain(text: str, rules: list[tuple[str, str]]) -> str:
    """The pack's plain-wording rules applied to a reason written for the review files."""
    for pattern, replacement in rules:
        text = re.sub(pattern, replacement, text)
    return text


def write_rows_to_check(
    wb: Workbook, con: duckdb.DuckDBPyConnection, business_id: str, rules: list[tuple[str, str]]
) -> None:
    ws = wb.create_sheet(SHEET_ROWS_TO_CHECK)
    rows = fetch(
        con,
        "SELECT rel_path, sheet, source_row, record_kind, reason, cells FROM ops.review_queue "
        "WHERE business_id = ? ORDER BY rel_path, sheet, source_row",
        [business_id],
    )
    columns = [
        Column("File", width=34, wrap=True),
        Column("Sheet or page", width=14),
        Column("Row in file", COUNT, 10),
        Column("What it is", width=16),
        Column("What needs checking", width=62, wrap=True),
        Column("What the file says in that row", width=58, wrap=True),
    ]
    write_title(
        ws,
        SHEET_ROWS_TO_CHECK,
        "These rows from your files were not used in the report because something in them is unclear "
        "or wrong. "
        "Nothing was guessed and nothing was thrown away. Correct them in your files (or confirm them), "
        "then run U-Spire again and they will be included.",
        len(columns),
    )
    body = [
        (
            r["rel_path"],
            r["sheet"],
            r["source_row"] or None,
            (r["record_kind"] or "").replace("_", " ").capitalize(),
            plain(r["reason"], rules),
            " | ".join(c for c in (r["cells"] or []) if c),
        )
        for r in rows
    ]
    write_table(
        ws,
        columns,
        body,
        4,
        empty_message="Nothing to check: every row that holds a record was used in this report.",
    )
    finish_sheet(ws, tab_color="C00000" if body else "548235")


def write_data_health(
    wb: Workbook,
    con: duckdb.DuckDBPyConnection,
    business_id: str,
    health: Health,
    issue_labels: dict[str, str],
) -> None:
    ws = wb.create_sheet(SHEET_DATA_HEALTH)
    ws.sheet_view.showGridLines = False
    columns = [
        Column("File", width=44, wrap=True),
        Column("Rows read", COUNT, 12),
        Column("Used in this report", COUNT, 14),
        Column("Waiting for your check", COUNT, 14),
        Column("Left out on purpose", COUNT, 14),
        Column("Left out because", width=64, wrap=True),
        Column("Adds up?", width=11, align="center"),
    ]
    write_title(
        ws,
        SHEET_DATA_HEALTH,
        "Proof that nothing was lost. Every row in every file you gave us is either used in the report, "
        "waiting "
        "for your check, or left out on purpose (such as blank lines, titles and total lines). "
        "The three always add up to the rows read.",
        len(columns),
    )
    r = 4
    if health.balanced:
        verdict = (
            f"Every row is accounted for. {health.rows_read:,} rows were read from "
            f"{len(health.files)} files: "
            f"{health.loaded:,} used in this report, {health.rows_flagged:,} waiting for your check, "
            f"{health.rows_skipped:,} left out on purpose."
        )
        fill = GREEN_FILL
    else:
        verdict = "THE ROWS DO NOT ADD UP. Do not rely on this report until the files below are checked."
        fill = RED_FILL
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=len(columns))
    c = ws.cell(row=r, column=1, value=verdict)
    c.font = Font(name="Calibri", size=12, bold=True)
    c.fill = fill
    c.alignment = Alignment(wrap_text=True, vertical="center")
    ws.row_dimensions[r].height = 36

    body, fills = [], []
    for f in health.files:
        left_out = "; ".join(
            f"{words(k, SKIP_WORDS)}: {n:,}"
            for k, n in sorted(json.loads(f["skipped_reasons"] or "{}").items())
        )
        body.append(
            (
                f["rel_path"] + ("  (replaced by a newer copy)" if f["file_status"] == "replaced" else ""),
                f["rows_read"],
                f["rows_loaded"],
                f["rows_flagged"],
                f["rows_skipped"],
                left_out,
                "Yes" if f["balanced"] else "NO",
            )
        )
        fills.append(None if f["balanced"] else RED_FILL)
    totals = {1: health.rows_read, 2: health.loaded, 3: health.rows_flagged, 4: health.rows_skipped}
    nxt = write_table(
        ws,
        columns,
        body,
        r + 2,
        fills=fills,
        totals=totals,
        empty_message="No files were read.",
        freeze=False,
        filters=False,
    )

    nxt += 1
    ws.cell(row=nxt, column=1, value="Why rows are waiting for your check").font = BOLD
    nxt += 1
    reasons = [
        (words(code, {**CORE_ISSUE_LABELS, **issue_labels}), n) for code, n in health.flagged.most_common()
    ]
    if reasons:
        for label, n in reasons:
            ws.cell(row=nxt, column=1, value=label)
            c = ws.cell(row=nxt, column=2, value=n)
            c.number_format = COUNT
            nxt += 1
        ws.cell(row=nxt, column=1, value="Each row is listed on the Rows to check sheet.").font = Font(
            name="Calibri", size=10, italic=True, color=GREY
        )
    else:
        ws.cell(row=nxt, column=1, value="None.")
    finish_sheet(ws, tab_color="2F5597", landscape=True)


def save_workbook(wb: Workbook, target: Path) -> Path:
    """Write to a temporary file, then swap it in, so a half-written report never replaces a good one."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".xlsx.tmp")
    wb.save(tmp)
    try:
        os.replace(tmp, target)
    except PermissionError as exc:
        tmp.unlink(missing_ok=True)
        raise ReportError(f"{target.name} is open in Excel. Close it and run the report again.") from exc
    return target


def build_report(con: duckdb.DuckDBPyConnection, business: Business, pack: ModuleType, out_dir: Path) -> Path:
    """The workbook for one business: the pack's sheets, then Rows to check and Data health."""
    health = read_health(con, business.business_id)
    if not health.files:
        raise ReportError(f"{business.business_id}: no files have been read for this business yet.")
    wb = Workbook()
    wb.remove(wb.active)
    pack.report_sheets(wb, con, business, health)
    labels = getattr(pack, "ISSUE_LABELS", {})
    write_rows_to_check(wb, con, business.business_id, getattr(pack, "PLAIN_WORDING", []))
    write_data_health(wb, con, business.business_id, health, labels)
    report_name = getattr(pack, "REPORT_NAME", "Report")
    wb.active = 0
    wb.properties.title = f"{business.name}: {report_name.lower()}"
    wb.properties.creator = "U-Spire"
    safe = "".join(ch for ch in business.name if ch not in '\\/:*?"<>|').strip()
    return save_workbook(wb, out_dir / business.business_id / f"{safe} - {report_name}.xlsx")
