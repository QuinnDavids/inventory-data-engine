"""Stage 2, extract (bronze): read each landed file into raw rows, every value as text, with lineage.

Reads only the landed copy, never the original. A file is read once per fingerprint: running again
adds nothing. If the reader or header detector version changes, files are re-read and their old rows
replaced, because bronze can always be rebuilt from the raw copy.

Per file the outcome is recorded in bronze.file_read:
  read         every row stored (rows_read equals the rows in bronze.raw_rows, checked)
  unsupported  no reader for this format yet (e.g. photos); nothing is dropped silently
  failed       the reader raised; the error is kept

Per sheet the header found (or not) is recorded in bronze.sheet_layout, see engine.core.header.
Rows are never removed because of the layout: titles, headers and totals all stay in raw_rows.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import duckdb
import pandas as pd

from engine.core.header import DETECTOR_VERSION, detect_file
from engine.core.ingest import new_run_id
from engine.core.readers import READER_VERSION, UnsupportedFormat, read_file

BRONZE_VERSION = f"r{READER_VERSION}+h{DETECTOR_VERSION}"


@dataclass
class BronzeSummary:
    run_id: str
    business_id: str
    read: list[str] = field(default_factory=list)
    already_read: list[str] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    needs_review: list[tuple[str, str, str]] = field(default_factory=list)
    rows: int = 0


def _pending(con: duckdb.DuckDBPyConnection, business_id: str) -> list[tuple[str, str, str, str]]:
    """Landed files not yet read by the current reader: (sha256, rel_path, landing_path, already_read)."""
    return con.execute(
        """
        SELECT m.sha256, min(m.rel_path), min(m.landing_path),
               coalesce(any_value(f.reader_version) = ? AND any_value(f.status) = 'read', false)
        FROM ops.file_manifest m
        LEFT JOIN bronze.file_read f
          ON f.business_id = m.business_id AND f.source_file_hash = m.sha256
        WHERE m.business_id = ?
        GROUP BY m.sha256
        ORDER BY min(m.rel_path)
        """,
        [BRONZE_VERSION, business_id],
    ).fetchall()


def extract(con: duckdb.DuckDBPyConnection, business_id: str, run_id: str | None = None) -> BronzeSummary:
    run_id = run_id or new_run_id()
    summary = BronzeSummary(run_id, business_id)
    started = datetime.now()
    con.execute(
        "INSERT INTO ops.run_log (run_id, business_id, stage, started_at, status) VALUES (?, ?, ?, ?, ?)",
        [run_id, business_id, "bronze", started, "running"],
    )
    try:
        for sha, rel_path, landed, done in _pending(con, business_id):
            if done:
                summary.already_read.append(rel_path)
                continue
            _extract_one(con, summary, sha, rel_path, Path(landed), run_id)
    except Exception as exc:
        con.execute(
            "UPDATE ops.run_log SET finished_at = ?, status = 'failed', message = ? WHERE run_id = ?",
            [datetime.now(), repr(exc), run_id],
        )
        raise
    counts = {
        "failed": len(summary.failed),
        "unsupported": len(summary.unsupported),
        "sheet headers need review": len(summary.needs_review),
    }
    message = ", ".join(f"{n} {what}" for what, n in counts.items() if n) or None
    con.execute(
        "UPDATE ops.run_log SET finished_at = ?, status = ?, files_seen = ?, files_new = ?, "
        "files_unchanged = ?, message = ? WHERE run_id = ?",
        [
            datetime.now(),
            "partial" if summary.failed else "success",
            len(summary.read) + len(summary.already_read) + len(summary.unsupported) + len(summary.failed),
            len(summary.read),
            len(summary.already_read),
            message,
            run_id,
        ],
    )
    return summary


def _extract_one(
    con: duckdb.DuckDBPyConnection, summary: BronzeSummary, sha: str, rel_path: str, landed: Path, run_id: str
) -> None:
    bid = summary.business_id
    result = None
    review: list[tuple[str, str, str]] = []
    try:
        result = read_file(landed)
        status, error = "read", None
    except UnsupportedFormat as exc:
        status, error = "unsupported", f"no reader for {exc}"
        summary.unsupported.append(rel_path)
    except Exception as exc:
        status, error = "failed", repr(exc)
        summary.failed[rel_path] = error

    con.execute("BEGIN")
    try:
        con.execute("DELETE FROM bronze.raw_rows WHERE business_id = ? AND source_file_hash = ?", [bid, sha])
        con.execute("DELETE FROM bronze.file_read WHERE business_id = ? AND source_file_hash = ?", [bid, sha])
        con.execute(
            "DELETE FROM bronze.sheet_layout WHERE business_id = ? AND source_file_hash = ?", [bid, sha]
        )
        n_rows = 0
        if result is not None:
            frame = pd.DataFrame(
                {
                    "business_id": bid,
                    "source_file_hash": sha,
                    "sheet": [r.sheet for r in result.rows],
                    "source_row": [r.row for r in result.rows],
                    "cells": [r.cells for r in result.rows],
                    "run_id": run_id,
                }
            )
            n_rows = len(frame)
            if n_rows:
                con.register("new_rows", frame)
                con.execute(
                    "INSERT INTO bronze.raw_rows "
                    "SELECT business_id, source_file_hash, sheet, source_row, cells, run_id FROM new_rows"
                )
                con.unregister("new_rows")
            stored = con.execute(
                "SELECT count(*) FROM bronze.raw_rows WHERE business_id = ? AND source_file_hash = ?",
                [bid, sha],
            ).fetchone()[0]
            if stored != n_rows:
                raise RuntimeError(f"{rel_path}: read {n_rows} rows but stored {stored}")
            layouts = detect_file(result.format, result.rows)
            con.executemany(
                "INSERT INTO bronze.sheet_layout VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    [
                        bid,
                        sha,
                        lay.sheet,
                        lay.status,
                        lay.header_row,
                        lay.header_cells,
                        lay.data_start_row,
                        lay.confidence,
                        lay.runner_up_row,
                        lay.runner_up_score,
                        lay.reason,
                        run_id,
                    ]
                    for lay in layouts
                ],
            )
            review = [(rel_path, lay.sheet, lay.reason) for lay in layouts if lay.status == "needs_review"]
        con.execute(
            "INSERT INTO bronze.file_read VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                bid,
                sha,
                rel_path,
                result.format if result else None,
                status,
                BRONZE_VERSION,
                result.encoding if result else None,
                result.delimiter if result else None,
                len(result.sheets) if result else None,
                n_rows if result else None,
                error,
                run_id,
            ],
        )
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    if status == "read":
        summary.read.append(rel_path)
        summary.rows += n_rows
        summary.needs_review.extend(review)
