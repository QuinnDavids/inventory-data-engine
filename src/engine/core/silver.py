"""Stage 3, map and clean (silver): bronze text rows to the domain pack's standard tables.

Domain-agnostic. For each sheet whose header bronze found (status detected or continued):
  1. map    reuse a confirmed mapping for this layout from ops.mapping_profile, or match the columns
            and choose the record kind (engine.core.match). Any score below the threshold, and the
            whole sheet waits in the review file; none of its rows is loaded.
  2. dates  decide day/month order per layout and date column from evidence (engine.core.values);
            an unconfirmed order holds only the values that could be read both ways.
  3. parse  every non-blank row below the header, each value by its field's type. A value that
            cannot be read stays empty with an issue on the row; the row is never dropped.
  4. build  the domain pack turns parsed rows into its tables (it matches every row to a product
            and scores unit factors). Its lookup tables (LOOKUP_TABLES, e.g. the products found) are
            written too; they describe the business as a whole, not rows of a file.
Sheets bronze could not place (needs_review) are recorded as header_needs_review and never mapped.
A file version replaced by a newer one at the same path is left out (engine.core.ingest), so a
book saved again with more rows does not load its old rows twice.

Silver is rebuilt for the whole business on each run, so reruns give the same rows. Every row keeps
its lineage: source file fingerprint, sheet, source row, run ID and mapping version.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import duckdb
import pandas as pd

from engine.core.ingest import new_run_id, replaced_versions
from engine.core.match import MATCH_THRESHOLD, check_values, choose_kind, match_columns, normalise_header
from engine.core.profile import (
    ReviewItem,
    ensure_profile,
    header_key,
    header_status,
    load_profile,
    write_review_file,
)
from engine.core.values import (
    DateEvidence,
    Parsed,
    parse_date,
    parse_money,
    parse_month_end,
    parse_number,
    score_date_order,
)
from engine.domains import get_pack

MAPPER_VERSION = "1"
DATE_TYPES = ("date", "month_date")
CONTEXT_SHEETS = ("paragraphs",)

CORE_DDL = """
CREATE SCHEMA IF NOT EXISTS silver;
CREATE TABLE IF NOT EXISTS silver.sheet_mapping (
    business_id        VARCHAR NOT NULL,
    source_file_hash   VARCHAR NOT NULL,
    sheet              VARCHAR NOT NULL,
    rel_path           VARCHAR NOT NULL,
    status             VARCHAR NOT NULL,
    kind               VARCHAR,
    kind_confidence    DOUBLE,
    min_column_confidence DOUBLE,
    source             VARCHAR,
    layout_key         VARCHAR,
    columns            VARCHAR,
    date_orders        VARCHAR,
    mapping_version    VARCHAR,
    rows_parsed        INTEGER,
    reason             VARCHAR,
    run_id             VARCHAR NOT NULL,
    PRIMARY KEY (business_id, source_file_hash, sheet)
);
CREATE TABLE IF NOT EXISTS silver.review_item (
    business_id        VARCHAR NOT NULL,
    item_id            VARCHAR NOT NULL,
    decision_type      VARCHAR NOT NULL,
    decision_key       VARCHAR NOT NULL,
    subject            VARCHAR,
    proposed           VARCHAR,
    confidence         DOUBLE,
    reason             VARCHAR,
    file               VARCHAR,
    sheet              VARCHAR,
    sheets             INTEGER,
    run_id             VARCHAR NOT NULL,
    PRIMARY KEY (business_id, item_id)
);
"""


@dataclass
class ParsedRow:
    source_row: int
    values: dict[str, Parsed]
    raw: dict[str, str]


@dataclass
class MappedSheet:
    source_file_hash: str
    rel_path: str
    sheet: str
    kind: str
    columns: dict[str, int]
    layout_key: str
    context: list[str]
    data_start_row: int
    raw_rows: list[tuple[int, list[str]]]
    headers: list[str] = field(default_factory=list)
    date_orders: dict[str, str | None] = field(default_factory=dict)
    mapping_version: str = ""
    rows: list[ParsedRow] = field(default_factory=list)


@dataclass
class BuildContext:
    business_id: str
    run_id: str
    profile: dict
    threshold: float
    title_date_order: str | None
    sheets_unread: int = 0


@dataclass
class BuildResult:
    tables: dict[str, list[dict]]
    review: list[ReviewItem]


@dataclass
class SilverSummary:
    run_id: str
    business_id: str
    sheets_applied: int = 0
    sheets_review: int = 0
    sheets_header_review: int = 0
    rows: dict[str, int] = field(default_factory=dict)
    review_items: int = 0
    review_file: Path | None = None


def ensure_silver(con: duckdb.DuckDBPyConnection, pack) -> None:
    ensure_profile(con)
    con.execute(CORE_DDL)
    con.execute(pack.SILVER_DDL)


def layout_key(headers: list[str]) -> str:
    return "|".join(normalise_header(h) for h in headers)


def _version(*parts: object) -> str:
    raw = json.dumps([MAPPER_VERSION, *parts], sort_keys=True, default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]


def _load(con, business_id):
    replaced = replaced_versions(con, business_id)
    layouts = con.execute(
        "SELECT l.source_file_hash, f.rel_path, l.sheet, l.status, l.header_row, l.header_cells, "
        "l.data_start_row FROM bronze.sheet_layout l "
        "JOIN bronze.file_read f USING (business_id, source_file_hash) "
        "WHERE l.business_id = ? AND f.status = 'read' ORDER BY f.rel_path, l.sheet",
        [business_id],
    ).fetchall()
    layouts = [lay for lay in layouts if lay[0] not in replaced]
    raw: dict[tuple[str, str], list[tuple[int, list[str]]]] = defaultdict(list)
    for sha, sheet, row, cells in con.execute(
        "SELECT source_file_hash, sheet, source_row, cells FROM bronze.raw_rows WHERE business_id = ? "
        "ORDER BY source_file_hash, sheet, source_row",
        [business_id],
    ).fetchall():
        if sha not in replaced:
            raw[(sha, sheet)].append((row, list(cells)))
    return layouts, raw


def _cell(cells: list[str], i: int) -> str:
    return cells[i].strip() if i < len(cells) and cells[i] is not None else ""


def _repeat_or_total(cells: list[str], headers: list[str]) -> bool:
    """Rows validate will skip anyway (a repeated header, a total line): no evidence about a column."""
    norm = [normalise_header(c or "") for c in cells]
    if [c for c in norm if c] == [h for h in (normalise_header(x or "") for x in headers) if h]:
        return True
    first = next((c for c in norm if c), "")
    return first.startswith(("total", "grand total", "sub total", "subtotal"))


def _map_sheets(layouts, raw, pack, profile, threshold, run_id, business_id):
    mapped: list[MappedSheet] = []
    mapping_rows: list[dict] = []
    review: dict[str, list] = {}
    for sha, rel, sheet, status, header_row, headers, start in layouts:
        status = header_status(profile, status, headers)
        base = {
            "business_id": business_id,
            "source_file_hash": sha,
            "sheet": sheet,
            "rel_path": rel,
            "run_id": run_id,
        }
        if status == "needs_review":
            mapping_rows.append(
                {
                    **base,
                    "status": "header_needs_review",
                    "reason": "bronze could not place the header row with confidence",
                }
            )
            hkey = header_key(headers)
            if hkey and profile.get(("header_row", hkey)) != "no":
                if hkey not in review:
                    review[hkey] = [
                        ReviewItem(
                            "header_row",
                            hkey,
                            f"row {header_row}: " + " | ".join(c for c in headers if c and c.strip()),
                            "",
                            0.0,
                            "are these the column headings? yes or no",
                            rel,
                            sheet,
                        )
                    ]
                else:
                    review[hkey][0].sheets += 1
            continue
        if status not in ("detected", "continued"):
            continue
        headers = list(headers)
        key = layout_key(headers)
        rows = raw[(sha, sheet)]
        context = [rel, sheet]
        context += [" ".join(c for c in cells if c) for r, cells in rows if r < start]
        for ctx_sheet in CONTEXT_SHEETS:
            context += [" ".join(c for c in cells if c) for _, cells in raw.get((sha, ctx_sheet), [])]
        saved = profile.get(("sheet_map", key))
        if saved:
            columns = {f: i for i, f in enumerate(saved["columns"]) if f}
            kind, kind_conf, col_conf, source = saved["kind"], 1.0, 1.0, "profile"
            col_report = [
                {
                    "header": h,
                    "field": saved["columns"][i] if i < len(saved["columns"]) else None,
                    "confidence": 1.0,
                }
                for i, h in enumerate(headers)
            ]
        else:
            data_rows = [cells for r, cells in rows if r >= start and not _repeat_or_total(cells, headers)]
            matches = check_values(
                match_columns(headers, pack.FIELDS), data_rows, pack.FIELDS, getattr(pack, "ZERO_WORDS", ())
            )
            choice = choose_kind({m.field for m in matches if m.field}, " ".join(context), pack.KINDS)
            kind, kind_conf, source = choice.kind, choice.confidence, "auto"
            col_conf = min((m.confidence for m in matches), default=1.0)
            columns = {m.field: m.index for m in matches if m.field}
            col_report = [{"header": m.header, "field": m.field, "confidence": m.confidence} for m in matches]
            if kind is None or kind_conf < threshold or col_conf < threshold:
                weak = [m for m in matches if m.confidence < threshold]
                reason = "; ".join(
                    (
                        [
                            f"record kind unclear ({kind or 'none qualifies'} at {kind_conf:.2f}"
                            + (f": {choice.note})" if choice.note else ")")
                        ]
                        if kind is None or kind_conf < threshold
                        else []
                    )
                    + [
                        f"column '{m.header}' unsure ({m.best_guess or 'no field'} at {m.confidence:.2f}"
                        + (f": {m.note})" if m.note else ")")
                        for m in weak
                    ]
                )
                mapping_rows.append(
                    {
                        **base,
                        "status": "needs_review",
                        "kind": kind,
                        "kind_confidence": kind_conf,
                        "min_column_confidence": col_conf,
                        "source": "auto",
                        "layout_key": key,
                        "columns": json.dumps(col_report),
                        "reason": reason,
                    }
                )
                if key not in review:
                    items = [
                        ReviewItem(
                            "kind",
                            key,
                            "record kind",
                            kind or "",
                            kind_conf,
                            f"yes, or one of: {', '.join(k.name for k in pack.KINDS)}",
                            rel,
                            sheet,
                            evidence=choice.note,
                        )
                    ]
                    items += [
                        ReviewItem(
                            "column",
                            key,
                            m.header,
                            m.field or m.best_guess or "",
                            m.confidence,
                            "yes, a field name, or 'none' (every column must be answered)",
                            rel,
                            sheet,
                            1,
                            m.index,
                            m.note,
                        )
                        for m in matches
                    ]
                    review[key] = items
                else:
                    for it in review[key]:
                        it.sheets += 1
                continue
        ms = MappedSheet(sha, rel, sheet, kind, columns, key, context, start, rows, headers)
        mapped.append(ms)
        mapping_rows.append(
            {
                **base,
                "status": "applied",
                "kind": kind,
                "kind_confidence": kind_conf,
                "min_column_confidence": col_conf,
                "source": source,
                "layout_key": key,
                "columns": json.dumps(col_report),
                "reason": None,
            }
        )
    return mapped, mapping_rows, [it for items in review.values() for it in items]


def _date_orders(mapped, pack, profile, threshold):
    types = {f.name: f.value_type for f in pack.FIELDS}
    evidence: dict[tuple[str, str], DateEvidence] = defaultdict(DateEvidence)
    example: dict[tuple[str, str], MappedSheet] = {}
    sheets: dict[tuple[str, str], int] = defaultdict(int)
    for ms in mapped:
        for f, i in ms.columns.items():
            if types.get(f) in DATE_TYPES:
                vals = [_cell(cells, i) for r, cells in ms.raw_rows if r >= ms.data_start_row]
                evidence[(ms.layout_key, f)] += DateEvidence.of(vals)
                example.setdefault((ms.layout_key, f), ms)
                sheets[(ms.layout_key, f)] += 1
    business = sum(evidence.values(), DateEvidence())
    orders: dict[tuple[str, str], str | None] = {}
    review: list[ReviewItem] = []
    for (key, f), ev in evidence.items():
        saved = profile.get(("date_order", f"{key}#{f}"))
        if saved:
            orders[(key, f)] = saved
            continue
        order, conf = score_date_order(ev, business)
        if conf >= threshold:
            orders[(key, f)] = order
        else:
            orders[(key, f)] = None
            ms = example[(key, f)]
            header = ms.headers[ms.columns[f]] if ms.columns[f] < len(ms.headers) else f
            review.append(
                ReviewItem(
                    "date_order",
                    f"{key}#{f}",
                    header,
                    order or "",
                    conf,
                    "'dmy' = day first (05/02 is 5 Feb), 'mdy' = month first",
                    ms.rel_path,
                    ms.sheet,
                    sheets[(key, f)],
                    ms.columns[f],
                    f"day-first only {ev.dmy_only}, month-first only {ev.mdy_only}, could be either "
                    f"{ev.ambiguous}; whole business: day-first {business.dmy_only}, month-first "
                    f"{business.mdy_only}",
                )
            )
    title_order, title_conf = score_date_order(business)
    return orders, (title_order if title_conf >= threshold else None), review


def _parse_rows(ms: MappedSheet, pack) -> None:
    types = {f.name: f.value_type for f in pack.FIELDS}
    for r, cells in ms.raw_rows:
        if r < ms.data_start_row or not any((c or "").strip() for c in cells):
            continue
        values: dict[str, Parsed] = {}
        raw: dict[str, str] = {}
        for f, i in ms.columns.items():
            text = _cell(cells, i)
            raw[f] = text
            t = types.get(f, "text")
            if t == "date":
                values[f] = parse_date(text, ms.date_orders.get(f))
            elif t == "month_date":
                values[f] = parse_month_end(text, ms.date_orders.get(f))
            elif t == "number":
                values[f] = parse_number(text, pack.ZERO_WORDS)
            elif t == "money":
                values[f] = parse_money(text)
            else:
                values[f] = Parsed(text or None, None if text else "missing")
        ms.rows.append(ParsedRow(r, values, raw))


def _write(con, table: str, business_id: str, rows: list[dict]) -> None:
    con.execute(f"DELETE FROM {table} WHERE business_id = ?", [business_id])
    if not rows:
        return
    cols = [c[0] for c in con.execute(f"SELECT * FROM {table} LIMIT 0").description]
    frame = pd.DataFrame(rows).reindex(columns=cols)
    for c in cols:
        if frame[c].dtype == object:
            frame[c] = frame[c].astype(object).where(frame[c].notna(), None)
    con.register("silver_new", frame)
    con.execute(f"INSERT INTO {table} SELECT * FROM silver_new")
    con.unregister("silver_new")


def build_silver(
    con: duckdb.DuckDBPyConnection,
    business_id: str,
    domain: str = "inventory",
    review_dir: Path | None = None,
    run_id: str | None = None,
    threshold: float = MATCH_THRESHOLD,
) -> SilverSummary:
    pack = get_pack(domain)
    ensure_silver(con, pack)
    run_id = run_id or new_run_id()
    summary = SilverSummary(run_id, business_id)
    con.execute(
        "INSERT INTO ops.run_log (run_id, business_id, stage, started_at, status) VALUES (?, ?, ?, ?, ?)",
        [run_id, business_id, "silver", datetime.now(), "running"],
    )
    try:
        profile = load_profile(con, business_id)
        layouts, raw = _load(con, business_id)
        mapped, mapping_rows, review = _map_sheets(
            layouts, raw, pack, profile, threshold, run_id, business_id
        )
        orders, title_order, date_review = _date_orders(mapped, pack, profile, threshold)
        review += date_review
        for ms in mapped:
            ms.date_orders = {f: orders.get((ms.layout_key, f)) for f in ms.columns}
            ms.mapping_version = _version(
                ms.kind, sorted(ms.columns.items()), sorted((k, v) for k, v in ms.date_orders.items() if v)
            )
            _parse_rows(ms, pack)
        unread = sum(m["status"] != "applied" for m in mapping_rows)
        result = pack.build(
            mapped, BuildContext(business_id, run_id, profile, threshold, title_order, unread)
        )
        review += result.review

        by_sheet = {(ms.source_file_hash, ms.sheet): ms for ms in mapped}
        for m in mapping_rows:
            ms = by_sheet.get((m["source_file_hash"], m["sheet"]))
            if ms:
                m["mapping_version"] = ms.mapping_version
                m["date_orders"] = json.dumps(ms.date_orders)
                m["rows_parsed"] = len(ms.rows)

        con.execute("BEGIN")
        try:
            for table in pack.SILVER_TABLES:
                rows = result.tables.get(table, [])
                _write(con, f"silver.{table}", business_id, rows)
                summary.rows[table] = len(rows)
            for table in getattr(pack, "LOOKUP_TABLES", ()):
                _write(con, f"silver.{table}", business_id, result.tables.get(table, []))
            _write(con, "silver.sheet_mapping", business_id, mapping_rows)
            _write(
                con,
                "silver.review_item",
                business_id,
                [
                    {
                        "business_id": business_id,
                        "item_id": it.item_id,
                        "decision_type": it.decision_type,
                        "decision_key": it.decision_key,
                        "subject": it.subject,
                        "proposed": it.proposed,
                        "confidence": it.confidence,
                        "reason": it.reason,
                        "file": it.file,
                        "sheet": it.sheet,
                        "sheets": it.sheets,
                        "run_id": run_id,
                    }
                    for it in review
                ],
            )
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        if review_dir is not None:
            summary.review_file = write_review_file(
                review, Path(review_dir) / business_id / "mapping_review.csv"
            )
    except Exception as exc:
        con.execute(
            "UPDATE ops.run_log SET finished_at = ?, status = 'failed', message = ? WHERE run_id = ?",
            [datetime.now(), repr(exc), run_id],
        )
        raise
    summary.sheets_applied = sum(m["status"] == "applied" for m in mapping_rows)
    summary.sheets_review = sum(m["status"] == "needs_review" for m in mapping_rows)
    summary.sheets_header_review = sum(m["status"] == "header_needs_review" for m in mapping_rows)
    summary.review_items = len(review)
    message = (
        f"{summary.sheets_applied} sheets mapped, {summary.sheets_review} sheets waiting for review, "
        f"{summary.sheets_header_review} with unconfirmed headers, {summary.review_items} review items"
    )
    con.execute(
        "UPDATE ops.run_log SET finished_at = ?, status = ?, message = ? WHERE run_id = ?",
        [datetime.now(), "success" if not review else "partial", message, run_id],
    )
    return summary
