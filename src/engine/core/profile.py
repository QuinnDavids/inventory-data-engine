"""Confirmed decisions (ops.mapping_profile) and the review file a person fills in.

Anything below the confidence threshold becomes a review item instead of being applied. The review
file is a CSV (opens in Excel) with one row per decision; the person fills the `decision` column:
  yes            accept the proposed answer
  <an answer>    a field name, a record kind, 'dmy' / 'mdy', a whole-number factor; 'none' = no field
  (blank)        undecided for the columns and record kind of a sheet layout: a new layout is used only
                 when every one of its columns is answered, because a confident guess about an
                 unfamiliar heading can still be wrong ("No." is a quantity in one book, a serial number
                 in another). For other decisions a blank accepts a proposal already above the threshold
`engine review` saves the answers in ops.mapping_profile, and every later run reuses them for that
business: a sheet layout once confirmed maps every file with the same headers.

Decision types and keys:
  sheet_map    key = layout key (the normalised headers)  value = {"kind": ..., "columns": [...]}
  date_order   key = layout key + "#" + field             value = "dmy" | "mdy"
  unit_factor  key = item key + "|" + unit                value = int
  header_row   key = the proposed heading row's text      value = "yes" | "no". Bronze could not
               place the header with confidence; 'yes' confirms its best row. Keyed by the headings,
               so one answer covers every file written with the same headings
  unit_word    key = the written unit word ('pck')         value = a unit name the pack knows ('pack');
               never accepted from a blank, however alike the proposal is
  product_match   key = the name's product key            value = {"product": a product's name} |
  product_code    key = the product code                          {"new": true} | {"none": true}
For a product question the answer is yes (the proposed product), another product's name, 'new' (a
product of its own) or 'none' (not a product).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

import duckdb
import pandas as pd

from engine.core.match import MATCH_THRESHOLD

PROFILE_DDL = """
CREATE SCHEMA IF NOT EXISTS ops;
CREATE TABLE IF NOT EXISTS ops.mapping_profile (
    business_id      VARCHAR NOT NULL,
    decision_type    VARCHAR NOT NULL,
    decision_key     VARCHAR NOT NULL,
    value            VARCHAR NOT NULL,
    confirmed_at     TIMESTAMP NOT NULL,
    note             VARCHAR,
    PRIMARY KEY (business_id, decision_type, decision_key)
);
"""

REVIEW_COLUMNS = [
    "item_id",
    "decision_type",
    "file",
    "sheet",
    "sheets",
    "subject",
    "column",
    "proposed",
    "confidence",
    "reason",
    "evidence",
    "decision_key",
    "decision",
]
NO_FIELD = ("none", "-", "no field", "ignore")


@dataclass
class ReviewItem:
    decision_type: str
    decision_key: str
    subject: str
    proposed: str
    confidence: float
    reason: str
    file: str = ""
    sheet: str = ""
    sheets: int = 1
    column: int | None = None
    evidence: str = ""

    @property
    def item_id(self) -> str:
        raw = f"{self.decision_type}|{self.decision_key}|{self.column}"
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]


def ensure_profile(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(PROFILE_DDL)


def header_key(cells) -> str:
    return "|".join(" ".join(str(c).lower().split()) for c in cells or [] if c and str(c).strip())


def header_status(profile: dict, status: str, cells) -> str:
    """A sheet whose header bronze was unsure of counts as detected once a person confirmed the row."""
    if status == "needs_review" and profile.get(("header_row", header_key(cells))) == "yes":
        return "detected"
    return status


def load_profile(con: duckdb.DuckDBPyConnection, business_id: str) -> dict[tuple[str, str], object]:
    ensure_profile(con)
    rows = con.execute(
        "SELECT decision_type, decision_key, value FROM ops.mapping_profile WHERE business_id = ?",
        [business_id],
    ).fetchall()
    return {(t, k): json.loads(v) for t, k, v in rows}


def save_decision(
    con: duckdb.DuckDBPyConnection,
    business_id: str,
    decision_type: str,
    key: str,
    value: object,
    note: str = "",
) -> None:
    ensure_profile(con)
    con.execute(
        "INSERT OR REPLACE INTO ops.mapping_profile VALUES (?, ?, ?, ?, ?, ?)",
        [business_id, decision_type, key, json.dumps(value), datetime.now(), note],
    )


def write_review_file(items: list[ReviewItem], path: Path) -> Path:
    """Write the review file, keeping any answers already typed in for items still open."""
    path.parent.mkdir(parents=True, exist_ok=True)
    typed: dict[str, str] = {}
    if path.exists():
        old = read_review_file(path)
        typed = dict(zip(old.item_id, old.decision, strict=True))
    rows = []
    for it in items:
        row = asdict(it)
        row["item_id"] = it.item_id
        row["confidence"] = round(it.confidence, 4)
        row["column"] = "" if it.column is None else it.column + 1
        row["decision"] = typed.get(it.item_id, "")
        rows.append(row)
    pd.DataFrame(rows, columns=REVIEW_COLUMNS).to_csv(path, index=False, encoding="utf-8-sig")
    return path


def read_review_file(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    for col in REVIEW_COLUMNS:
        if col not in df:
            df[col] = ""
    df["confidence"] = pd.to_numeric(df.confidence, errors="coerce").fillna(0.0)
    df["decision"] = df.decision.str.strip()
    return df


def _answer(row, threshold: float, blank_accepts: bool = True) -> tuple[bool, str]:
    """(decided, answer). 'yes' accepts the proposal; so does a blank on an already-confident row,
    unless blank_accepts is False (the columns of a sheet layout must each be answered)."""
    d = row.decision.strip()
    if d.lower() == "yes" or (not d and blank_accepts and row.confidence >= threshold):
        return True, row.proposed
    if not d:
        return False, ""
    return True, d


def apply_review_file(
    con: duckdb.DuckDBPyConnection,
    business_id: str,
    path: Path,
    domain: str = "inventory",
    threshold: float = MATCH_THRESHOLD,
    problems: list[str] | None = None,
) -> int:
    """Save every answered decision in the review file to ops.mapping_profile. Returns how many.

    Answers that cannot be used (an unknown field name, a factor that is not a number) are listed in
    `problems` when a list is given; otherwise they raise after the usable answers are saved.
    """
    collect = problems is not None
    problems = problems if collect else []
    from engine.domains import get_pack

    pack = get_pack(domain)
    field_names = {f.name for f in pack.FIELDS}
    kind_names = {k.name for k in pack.KINDS}
    df = read_review_file(path)
    saved = 0

    for key, group in df[df.decision_type.isin(["kind", "column"])].groupby("decision_key"):
        kind_rows = group[group.decision_type == "kind"]
        decided, kind = _answer(kind_rows.iloc[0], threshold, False) if len(kind_rows) else (False, "")
        if not decided:
            continue
        if kind not in kind_names:
            problems.append(f"{key}: '{kind}' is not a record kind ({', '.join(sorted(kind_names))})")
            continue
        cols = group[group.decision_type == "column"].copy()
        cols["n"] = cols.column.astype(int)
        columns: list[str | None] = [None] * (int(cols.n.max()) if len(cols) else 0)
        complete = True
        for r in cols.itertuples():
            ok, answer = _answer(r, threshold, False)
            if not ok:
                complete = False
                break
            if answer.lower() in NO_FIELD or answer == "":
                columns[r.n - 1] = None
            elif answer in field_names:
                columns[r.n - 1] = answer
            else:
                problems.append(f"{key} column {r.n}: '{answer}' is not a field name")
                complete = False
                break
        spec = next(k for k in pack.KINDS if k.name == kind)
        lacking = [" or ".join(g) for g in spec.required if not set(g) & set(columns)]
        if complete and lacking:
            problems.append(f"{key}: a {kind} sheet needs a column for {', '.join(lacking)}")
            complete = False
        if complete:
            save_decision(
                con, business_id, "sheet_map", key, {"kind": kind, "columns": columns}, "review file"
            )
            saved += 1

    for r in df[df.decision_type == "date_order"].itertuples():
        ok, answer = _answer(r, threshold)
        if ok and answer in ("dmy", "mdy"):
            save_decision(con, business_id, "date_order", r.decision_key, answer, "review file")
            saved += 1
        elif ok:
            problems.append(f"{r.decision_key}: date order must be 'dmy' or 'mdy', not '{answer}'")

    for r in df[df.decision_type == "unit_factor"].itertuples():
        ok, answer = _answer(r, threshold)
        if not ok:
            continue
        try:
            factor = int(float(answer))
        except ValueError:
            problems.append(f"{r.decision_key}: factor must be a whole number, not '{answer}'")
            continue
        if factor < 1:
            problems.append(f"{r.decision_key}: factor must be 1 or more")
            continue
        save_decision(con, business_id, "unit_factor", r.decision_key, factor, "review file")
        saved += 1

    for r in df[df.decision_type == "header_row"].itertuples():
        answer = r.decision.strip()
        if not answer:
            continue
        word = answer.lower()
        if word not in ("yes", "no"):
            problems.append(f"header {r.subject!r}: answer yes or no, not '{answer}'")
            continue
        save_decision(con, business_id, "header_row", r.decision_key, word, "review file")
        saved += 1

    unit_names = set(getattr(pack, "UNIT_NAMES", ()))
    for r in df[df.decision_type == "unit_word"].itertuples():
        ok, answer = _answer(r, threshold, blank_accepts=False)
        if not ok:
            continue
        unit = answer.strip().lower()
        if unit in NO_FIELD:
            continue
        if unit not in unit_names:
            problems.append(
                f"unit {r.decision_key!r}: '{answer}' is not a unit ({', '.join(sorted(unit_names))})"
            )
            continue
        save_decision(con, business_id, "unit_word", r.decision_key, unit, "review file")
        saved += 1

    for r in df[df.decision_type.isin(["product_match", "product_code"])].itertuples():
        ok, answer = _answer(r, threshold)
        if not ok:
            continue
        word = answer.strip().lower()
        if word in ("new", "none"):
            value = {word: True}
        elif answer.strip():
            value = {"product": answer.strip()}
        else:
            problems.append(f"{r.decision_key}: no product proposed; type a product's name, new or none")
            continue
        save_decision(con, business_id, r.decision_type, r.decision_key, value, "review file")
        saved += 1

    if problems and not collect:
        raise ValueError("Some review answers could not be used:\n  " + "\n  ".join(problems))
    return saved
