"""Stage 4, validate, flag and reconcile: every bronze row ends up in exactly one place.

Domain-agnostic. Silver keeps every parsed row with its issues; this stage decides, for every row
bronze read, one outcome:

  loaded    the row's records passed every check and are copied to the `clean` tables, which is
            what gold is built from
  flagged   the row goes to ops.review_queue with a reason code and a plain-English reason that
            quotes the written value (also written to review/<business>/flagged_rows.csv)
  skipped   on purpose, logged in ops.skipped_row with the reason

Skipped on purpose (only clear-cut cases; anything else unusual is flagged, never dropped):
  blank            no filled cell
  title            above the header row, at most one filled cell
  header           the header row (and any further header rows before the data starts)
  repeated_header  in the data area, exactly the header's text again (a header repeated per page)
  total            the first filled cell starts with total / totals / grand total / sub-total and
                   the row names none of the pack's identity fields (for inventory: no item, no
                   product code). A row that names an item is a record, whatever else it says.
  document_text    text outside any table in a document's context sheet (e.g. Word title lines,
                   which silver reads only for context such as a count date)
  replaced_by_newer_version
                   every row of a file version that a newer version at the same path replaced (a
                   book saved again with more rows); its rows are in the newer version

Flagged by the stage itself (the pack adds its own reasons through silver issues and its checks):
  file_unreadable, header_unconfirmed, sheet_mapping_unconfirmed, no_table_found, above_header,
  not_parsed, no_layout, check_failed

Checks: a record is loaded only if silver read it with no issue, it passes the pack's pandera
schema for its table, and the pack's whole-business checks (row_checks). One source row can make
several records (a transfer has an out and an in leg); it is loaded only if all of them pass.

Row balance, per file: rows read = rows loaded + rows flagged + rows skipped. Each term is counted
on its own (bronze.raw_rows, the clean tables, ops.review_queue, ops.skipped_row), and every row
read must sit in exactly one of the three, with nothing in them that bronze never read. If any file
does not balance, nothing is written (the transaction rolls back) and the run fails.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import duckdb
import pandas as pd
import pandera.pandas as pa

from engine.core.ingest import new_run_id, replaced_versions
from engine.core.match import MATCH_THRESHOLD
from engine.core.profile import header_status, load_profile
from engine.core.silver import CONTEXT_SHEETS, ensure_silver
from engine.domains import get_pack

TOTAL_LABEL = re.compile(r"^(?:grand\s*total|sub[\s\-]*total|totals?)\b", re.IGNORECASE)
KEY = ("source_file_hash", "sheet", "source_row")

CORE_TEXT = {
    "file_unreadable": "the file could not be read ({value})",
    "header_unconfirmed": "the header row of this sheet is not confirmed, so its rows cannot be read yet",
    "sheet_mapping_unconfirmed": "this sheet's columns or record kind are not confirmed yet "
    "(see the mapping review file)",
    "no_table_found": "no table was found in this sheet, so this text was not read as a record",
    "above_header": "the row sits above the header but holds several values; check it is not a record",
    "not_parsed": "the row is in the data area but no record was made from it",
    "no_layout": "bronze recorded no layout for this sheet",
    "check_failed": "failed a check",
}

DDL = """
CREATE SCHEMA IF NOT EXISTS clean;
CREATE TABLE IF NOT EXISTS ops.review_queue (
    business_id      VARCHAR NOT NULL,
    source_file_hash VARCHAR NOT NULL,
    rel_path         VARCHAR NOT NULL,
    sheet            VARCHAR NOT NULL,
    source_row       INTEGER NOT NULL,
    record_kind      VARCHAR,
    reasons          VARCHAR[] NOT NULL,
    reason           VARCHAR NOT NULL,
    cells            VARCHAR[],
    run_id           VARCHAR NOT NULL,
    PRIMARY KEY (business_id, source_file_hash, sheet, source_row)
);
CREATE TABLE IF NOT EXISTS ops.skipped_row (
    business_id      VARCHAR NOT NULL,
    source_file_hash VARCHAR NOT NULL,
    sheet            VARCHAR NOT NULL,
    source_row       INTEGER NOT NULL,
    reason           VARCHAR NOT NULL,
    run_id           VARCHAR NOT NULL,
    PRIMARY KEY (business_id, source_file_hash, sheet, source_row)
);
CREATE TABLE IF NOT EXISTS ops.reconciliation (
    business_id      VARCHAR NOT NULL,
    source_file_hash VARCHAR NOT NULL,
    rel_path         VARCHAR NOT NULL,
    file_status      VARCHAR NOT NULL,
    rows_read        INTEGER NOT NULL,
    rows_loaded      INTEGER NOT NULL,
    rows_flagged     INTEGER NOT NULL,
    rows_skipped     INTEGER NOT NULL,
    skipped_reasons  VARCHAR,
    balanced         BOOLEAN NOT NULL,
    run_id           VARCHAR NOT NULL,
    PRIMARY KEY (business_id, source_file_hash)
);
"""


class ReconciliationError(RuntimeError):
    """Rows read did not equal rows loaded + flagged + skipped for at least one file."""


@dataclass
class Layout:
    status: str
    header_row: int | None
    header_cells: list[str]
    data_start_row: int | None


@dataclass
class Mapping:
    status: str
    kind: str | None
    fields: list[str | None]


@dataclass
class ValidateSummary:
    run_id: str
    business_id: str
    files: int = 0
    rows_read: int = 0
    loaded: int = 0
    flagged: int = 0
    skipped: int = 0
    flag_reasons: Counter = field(default_factory=Counter)
    skip_reasons: Counter = field(default_factory=Counter)
    notes: list[str] = field(default_factory=list)
    review_file: Path | None = None


def ensure_validate(con: duckdb.DuckDBPyConnection, pack) -> None:
    ensure_silver(con, pack)
    con.execute(DDL)
    for t in pack.SILVER_TABLES:
        con.execute(f"CREATE TABLE IF NOT EXISTS clean.{t} AS SELECT * FROM silver.{t} LIMIT 0")
        have = {c[0] for c in con.execute(f"SELECT * FROM clean.{t} LIMIT 0").description}
        for name, typ in con.execute(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'silver' AND table_name = ? ORDER BY ordinal_position",
            [t],
        ).fetchall():
            if name not in have:
                con.execute(f'ALTER TABLE clean.{t} ADD COLUMN "{name}" {typ}')


def _filled(cells: list[str]) -> list[int]:
    return [i for i, c in enumerate(cells) if c is not None and str(c).strip()]


def _norm(cells: list[str]) -> list[str]:
    out = [re.sub(r"\s+", " ", (c or "").strip().lower()) for c in cells]
    while out and not out[-1]:
        out.pop()
    return out


def is_total_row(cells: list[str], identity_columns: list[int]) -> bool:
    """A total or footer line: its first filled cell starts with a total word and it names no record."""
    filled = _filled(cells)
    if not filled:
        return False
    first = filled[0]
    if not TOTAL_LABEL.match(str(cells[first]).strip()):
        return False
    return all(i == first or i not in filled for i in identity_columns)


def classify_row(
    row: int,
    cells: list[str],
    sheet: str,
    layout: Layout | None,
    mapping: Mapping | None,
    identity_columns: list[int],
) -> tuple[str, str]:
    """('skip', reason) | ('flag', code) | ('record', '') for one bronze row, before any record check."""
    filled = _filled(cells)
    if not filled:
        return "skip", "blank"
    if layout is None:
        return "flag", "no_layout"
    if layout.status == "no_table":
        return ("skip", "document_text") if sheet in CONTEXT_SHEETS else ("flag", "no_table_found")
    if layout.status not in ("detected", "continued"):
        return "flag", "header_unconfirmed"
    header, start = layout.header_row, layout.data_start_row
    if header is not None and row == header:
        return "skip", "header"
    if (header is not None and row < header) or (header is None and start is not None and row < start):
        return ("skip", "title") if len(filled) <= 1 else ("flag", "above_header")
    if start is not None and row < start:
        return "skip", "header"
    if mapping is None or mapping.status != "applied":
        return "flag", "sheet_mapping_unconfirmed"
    if layout.header_cells and _norm(cells) == _norm(layout.header_cells):
        return "skip", "repeated_header"
    if is_total_row(cells, identity_columns):
        return "skip", "total"
    return "record", ""


def _load(con, business_id, pack):
    files = con.execute(
        "SELECT source_file_hash, rel_path, status, error FROM bronze.file_read "
        "WHERE business_id = ? ORDER BY rel_path",
        [business_id],
    ).fetchall()
    profile = load_profile(con, business_id)
    layouts = {
        (sha, sheet): Layout(header_status(profile, status, hc), hr, list(hc or []), start)
        for sha, sheet, status, hr, hc, start in con.execute(
            "SELECT source_file_hash, sheet, status, header_row, header_cells, data_start_row "
            "FROM bronze.sheet_layout WHERE business_id = ?",
            [business_id],
        ).fetchall()
    }
    mappings = {}
    for sha, sheet, status, kind, columns in con.execute(
        "SELECT source_file_hash, sheet, status, kind, columns FROM silver.sheet_mapping "
        "WHERE business_id = ?",
        [business_id],
    ).fetchall():
        fields = [c.get("field") for c in json.loads(columns)] if columns else []
        mappings[(sha, sheet)] = Mapping(status, kind, fields)
    raw: dict[str, dict[str, list[tuple[int, list[str]]]]] = defaultdict(lambda: defaultdict(list))
    for sha, sheet, row, cells in con.execute(
        "SELECT source_file_hash, sheet, source_row, cells FROM bronze.raw_rows WHERE business_id = ? "
        "ORDER BY source_file_hash, sheet, source_row",
        [business_id],
    ).fetchall():
        raw[sha][sheet].append((row, list(cells)))
    tables = {
        t: con.execute(f"SELECT * FROM silver.{t} WHERE business_id = ?", [business_id]).df()
        for t in pack.SILVER_TABLES
    }
    return files, layouts, mappings, raw, tables


def _schema_problems(pack, tables: dict[str, pd.DataFrame]) -> list[tuple[str, int, str, str]]:
    out = []
    for t, df in tables.items():
        schema = pack.SCHEMAS.get(t)
        clean = df[df.issues.map(len) == 0] if len(df) else df
        if schema is None or not len(clean):
            continue
        try:
            schema.validate(clean, lazy=True)
        except pa.errors.SchemaErrors as err:
            fc = err.failure_cases
            whole = fc[fc["index"].isna()]
            if len(whole):
                raise RuntimeError(f"silver.{t} does not fit its schema: {whole.to_dict('records')}") from err
            for r in fc.itertuples(index=False):
                check = str(r.check)
                if check in pack.ISSUE_TEXT:
                    out.append((t, int(r.index), check, ""))
                else:
                    out.append((t, int(r.index), "check_failed", f"{r.column}: {check}"))
    return out


def _value(cells: list[str], fields: list[str | None], field_name: str | None) -> str:
    if field_name is None or field_name not in fields:
        return ""
    i = fields.index(field_name)
    return (cells[i] or "").strip() if i < len(cells) else ""


def reason_text(pack, problems: list[tuple[str, str]], cells: list[str], fields: list[str | None]) -> str:
    parts = []
    for code, extra in problems:
        template = pack.ISSUE_TEXT.get(code) or CORE_TEXT.get(code) or code.replace("_", " ")
        value = extra if code == "file_unreadable" else _value(cells, fields, pack.ISSUE_FIELD.get(code))
        text = template.format(value=value) if "{value" in template else template
        if extra and code != "file_unreadable":
            text += f" ({extra})"
        parts.append(text)
    return "; ".join(parts)


def _write(con, table: str, business_id: str, rows: list[dict]) -> None:
    con.execute(f"DELETE FROM {table} WHERE business_id = ?", [business_id])
    if not rows:
        return
    cols = [c[0] for c in con.execute(f"SELECT * FROM {table} LIMIT 0").description]
    frame = pd.DataFrame(rows).reindex(columns=cols)
    con.register("validate_new", frame)
    con.execute(f"INSERT INTO {table} SELECT * FROM validate_new")
    con.unregister("validate_new")


def _balance(con, business_id: str, pack, file_rows: dict[str, tuple[str, str]], run_id: str) -> list[dict]:
    """Count each outcome on its own and check every row read sits in exactly one of them."""
    loaded = " UNION ".join(
        f"SELECT DISTINCT source_file_hash, sheet, source_row FROM clean.{t} WHERE business_id = $b"
        for t in pack.SILVER_TABLES
    )
    sql = f"""
    WITH rd AS (SELECT source_file_hash, sheet, source_row FROM bronze.raw_rows WHERE business_id = $b),
    ld AS ({loaded}),
    fl AS (SELECT source_file_hash, sheet, source_row FROM ops.review_queue
           WHERE business_id = $b AND source_row > 0),
    sk AS (SELECT source_file_hash, sheet, source_row FROM ops.skipped_row WHERE business_id = $b),
    outcome AS (SELECT *, 'loaded' o FROM ld UNION ALL SELECT *, 'flagged' FROM fl
                UNION ALL SELECT *, 'skipped' FROM sk),
    per_row AS (SELECT source_file_hash, sheet, source_row, count(*) n FROM outcome GROUP BY ALL),
    hashes AS (SELECT source_file_hash FROM rd UNION SELECT source_file_hash FROM outcome)
    SELECT h.source_file_hash,
        (SELECT count(*) FROM rd WHERE rd.source_file_hash = h.source_file_hash),
        (SELECT count(*) FROM ld WHERE ld.source_file_hash = h.source_file_hash),
        (SELECT count(*) FROM fl WHERE fl.source_file_hash = h.source_file_hash),
        (SELECT count(*) FROM sk WHERE sk.source_file_hash = h.source_file_hash),
        (SELECT count(*) FROM per_row p WHERE p.source_file_hash = h.source_file_hash AND p.n > 1),
        (SELECT count(*) FROM per_row p ANTI JOIN rd USING (source_file_hash, sheet, source_row)
            WHERE p.source_file_hash = h.source_file_hash),
        (SELECT count(*) FROM rd ANTI JOIN per_row p USING (source_file_hash, sheet, source_row)
            WHERE rd.source_file_hash = h.source_file_hash)
    FROM hashes h
    """
    counts = {r[0]: r[1:] for r in con.execute(sql, {"b": business_id}).fetchall()}
    file_read_rows = dict(
        con.execute(
            "SELECT source_file_hash, coalesce(rows_read, 0) FROM bronze.file_read WHERE business_id = ?",
            [business_id],
        ).fetchall()
    )
    skip_reasons = defaultdict(Counter)
    for sha, reason, n in con.execute(
        "SELECT source_file_hash, reason, count(*) FROM ops.skipped_row WHERE business_id = ? GROUP BY ALL",
        [business_id],
    ).fetchall():
        skip_reasons[sha][reason] = n
    out = []
    for sha in sorted(set(file_rows) | set(counts)):
        rel, status = file_rows.get(sha, ("(not in bronze.file_read)", "unknown"))
        read, ld, fl, sk, twice, phantom, missing = counts.get(sha, (0, 0, 0, 0, 0, 0, 0))
        balanced = (
            read == ld + fl + sk
            and twice == 0
            and phantom == 0
            and missing == 0
            and read == file_read_rows.get(sha, 0)
        )
        out.append(
            {
                "business_id": business_id,
                "source_file_hash": sha,
                "rel_path": rel,
                "file_status": status,
                "rows_read": read,
                "rows_loaded": ld,
                "rows_flagged": fl,
                "rows_skipped": sk,
                "skipped_reasons": json.dumps(dict(sorted(skip_reasons[sha].items()))),
                "balanced": balanced,
                "run_id": run_id,
                "_detail": f"in two places {twice}, not read by bronze {phantom}, unaccounted {missing}, "
                f"bronze file_read says {file_read_rows.get(sha, 0)}",
            }
        )
    return out


def write_flagged_file(rows: list[dict], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    frame = pd.DataFrame(
        [
            {
                "file": r["rel_path"],
                "sheet": r["sheet"],
                "row": r["source_row"] or "",
                "record_kind": r["record_kind"] or "",
                "reasons": ", ".join(r["reasons"]),
                "reason": r["reason"],
                "row_as_written": " | ".join(c or "" for c in (r["cells"] or [])),
            }
            for r in rows
        ],
        columns=["file", "sheet", "row", "record_kind", "reasons", "reason", "row_as_written"],
    )
    frame.to_csv(path, index=False, encoding="utf-8-sig")
    return path


def validate(
    con: duckdb.DuckDBPyConnection,
    business_id: str,
    domain: str = "inventory",
    review_dir: Path | None = None,
    run_id: str | None = None,
    threshold: float = MATCH_THRESHOLD,
) -> ValidateSummary:
    pack = get_pack(domain)
    ensure_validate(con, pack)
    run_id = run_id or new_run_id()
    summary = ValidateSummary(run_id, business_id)
    con.execute(
        "INSERT INTO ops.run_log (run_id, business_id, stage, started_at, status) VALUES (?, ?, ?, ?, ?)",
        [run_id, business_id, "validate", datetime.now(), "running"],
    )
    try:
        files, layouts, mappings, raw, tables = _load(con, business_id, pack)
        replaced = replaced_versions(con, business_id)

        problems: dict[tuple, list[tuple[str, str]]] = defaultdict(list)
        records: dict[tuple, list[tuple[str, int]]] = defaultdict(list)
        for t, df in tables.items():
            for idx, sha, sheet, row, issues in zip(
                df.index, df.source_file_hash, df.sheet, df.source_row, df.issues, strict=True
            ):
                key = (sha, sheet, int(row))
                records[key].append((t, idx))
                for code in issues:
                    problems[key].append((code, ""))
        found, notes = pack.row_checks(tables, threshold)
        summary.notes = notes
        for t, idx, code, extra in _schema_problems(pack, tables) + found:
            r = tables[t].loc[idx]
            problems[(r.source_file_hash, r.sheet, int(r.source_row))].append((code, extra))

        loaded: list[tuple] = []
        flagged: list[dict] = []
        skipped: list[dict] = []
        file_rows = {sha: (rel, "replaced" if sha in replaced else status) for sha, rel, status, _ in files}
        for sha, rel, status, error in files:
            if status != "read" and sha not in replaced:
                flagged.append(
                    {
                        "business_id": business_id,
                        "source_file_hash": sha,
                        "rel_path": rel,
                        "sheet": "",
                        "source_row": 0,
                        "record_kind": None,
                        "reasons": ["file_unreadable"],
                        "reason": reason_text(pack, [("file_unreadable", f"{status}: {error}")], [], []),
                        "cells": [],
                        "run_id": run_id,
                    }
                )
        for sha, rel, _status, _ in files:
            for sheet, rows in raw.get(sha, {}).items():
                lay, mp = layouts.get((sha, sheet)), mappings.get((sha, sheet))
                fields = mp.fields if mp else []
                identity = [i for i, f in enumerate(fields) if f in pack.IDENTITY_FIELDS]
                for row, cells in rows:
                    key = (sha, sheet, row)
                    outcome, code = (
                        ("skip", "replaced_by_newer_version")
                        if sha in replaced
                        else classify_row(row, cells, sheet, lay, mp, identity)
                    )
                    found_problems = [(code, "")] if outcome == "flag" else []
                    if outcome == "record":
                        if key not in records:
                            found_problems = [("not_parsed", "")]
                        else:
                            seen: dict[str, str] = {}
                            for c, extra in problems.get(key, []):
                                seen.setdefault(c, extra)
                            found_problems = list(seen.items())
                    if outcome == "skip":
                        skipped.append(
                            {
                                "business_id": business_id,
                                "source_file_hash": sha,
                                "sheet": sheet,
                                "source_row": row,
                                "reason": code,
                                "run_id": run_id,
                            }
                        )
                        summary.skip_reasons[code] += 1
                    elif found_problems:
                        flagged.append(
                            {
                                "business_id": business_id,
                                "source_file_hash": sha,
                                "rel_path": rel,
                                "sheet": sheet,
                                "source_row": row,
                                "record_kind": mp.kind if mp else None,
                                "reasons": [c for c, _ in found_problems],
                                "reason": reason_text(pack, found_problems, cells, fields),
                                "cells": cells,
                                "run_id": run_id,
                            }
                        )
                        summary.flag_reasons.update(c for c, _ in found_problems)
                    else:
                        loaded.append(key)

        keys = pd.DataFrame(loaded, columns=list(KEY))
        keys["source_row"] = keys.source_row.astype("int64")
        con.execute("BEGIN")
        try:
            con.register("loaded_keys", keys)
            for t in pack.SILVER_TABLES:
                con.execute(f"DELETE FROM clean.{t} WHERE business_id = ?", [business_id])
                con.execute(
                    f"INSERT INTO clean.{t} BY NAME SELECT s.* FROM silver.{t} s "
                    f"SEMI JOIN loaded_keys k USING ({', '.join(KEY)}) WHERE s.business_id = ?",
                    [business_id],
                )
            con.unregister("loaded_keys")
            _write(con, "ops.review_queue", business_id, flagged)
            _write(con, "ops.skipped_row", business_id, skipped)
            recon = _balance(con, business_id, pack, file_rows, run_id)
            unbalanced = [r for r in recon if not r["balanced"]]
            if unbalanced:
                raise ReconciliationError(
                    "rows read != loaded + flagged + skipped for "
                    + "; ".join(
                        f"{r['rel_path']}: read {r['rows_read']}, loaded {r['rows_loaded']}, flagged "
                        f"{r['rows_flagged']}, skipped {r['rows_skipped']} ({r['_detail']})"
                        for r in unbalanced
                    )
                )
            _write(
                con,
                "ops.reconciliation",
                business_id,
                [{k: v for k, v in r.items() if k[0] != "_"} for r in recon],
            )
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        if review_dir is not None:
            summary.review_file = write_flagged_file(
                flagged, Path(review_dir) / business_id / "flagged_rows.csv"
            )
    except Exception as exc:
        con.execute(
            "UPDATE ops.run_log SET finished_at = ?, status = 'failed', message = ? WHERE run_id = ?",
            [datetime.now(), repr(exc)[:4000], run_id],
        )
        raise
    summary.files = len(recon)
    summary.rows_read = sum(r["rows_read"] for r in recon)
    summary.loaded = sum(r["rows_loaded"] for r in recon)
    summary.flagged = sum(r["rows_flagged"] for r in recon)
    summary.skipped = sum(r["rows_skipped"] for r in recon)
    message = (
        f"{summary.files} files balanced: read {summary.rows_read} = loaded {summary.loaded} + flagged "
        f"{summary.flagged} + skipped {summary.skipped}" + "".join(f"; {n}" for n in notes)
    )
    con.execute(
        "UPDATE ops.run_log SET finished_at = ?, status = ?, message = ? WHERE run_id = ?",
        [datetime.now(), "partial" if flagged else "success", message, run_id],
    )
    return summary
