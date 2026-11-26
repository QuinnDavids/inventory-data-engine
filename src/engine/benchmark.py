"""Accuracy benchmark, Phase 10: every physical row of a business's files scored against its answer key.

The unit is the physical row, because that is what the owner wrote and what the trust rules promise to
account for. row_truth.csv says what each row truly is:

  record   a real stock movement, count or price (it has targets in the answer key)
  bad      a row the generator broke on purpose (unknown item, unreadable number or date, ...)
  layout   a blank, title, header, total or footer line

The engine gives every row exactly one outcome (Phase 5): loaded into clean.*, flagged into
ops.review_queue, or skipped on purpose into ops.skipped_row. Each pair is judged:

  record  loaded, every value equal to the key  -> RECOVERED
          loaded, any value different           -> WRONG (a wrong number reached the report)
          flagged                               -> TO A PERSON (not wrong, not recovered either)
          skipped, or no outcome at all         -> WRONG (lost)
  bad     flagged                               -> CAUGHT (and whether the reason is the true one)
          loaded                                -> WRONG (bad data let in)
          skipped, or no outcome                -> WRONG (dropped silently, breaks "flag, never drop")
  layout  skipped                               -> right
          flagged                               -> extra review work, not wrong
          loaded, or no outcome                 -> WRONG
  and any loaded row at a position the key does not list is WRONG (made up)

"Every value" for a loaded record means: the product (each engine product stands for the true product
most of its clean rows belong to, as in score.py; when one true product is split over several engine
products, only the one with most rows counts and the others' rows have the wrong product),
batch number, date, movement type, quantity in base
units, unit cost and selling price for movements; product, batch, date and quantity for counts; product,
date, cost and selling price for prices. A location or expiry date the engine states must be the key's;
one the file does not carry is not invented and not counted against it. A row that gives two records
(a transfer's two legs) must give exactly the key's two. Quantities compare to 1e-6, money to the kobo.

Nothing is tuned here and nothing in the warehouse changes: the answer key comes from disk.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

import duckdb
import pandas as pd

from engine.config import PROJECT_ROOT
from engine.gold_check import _engine_to_true, _read

TABLES = ("stock_movement", "stock_count", "price_history")
LOCATION_WORDS = PROJECT_ROOT / "dbt" / "seeds" / "inventory_location_words.csv"
KEY_ID = {"stock_movement": "movement_id", "stock_count": "count_id", "price_history": "price_id"}

# What is compared per table: (field, engine column, key column).
FIELDS = {
    "stock_movement": [
        ("product", "variant_id", "variant_id"),
        ("batch", "batch_no", "batch_no"),
        ("date", "date", "date"),
        ("type", "movement_type", "type"),
        ("quantity", "qty_base_unit", "qty_base_unit"),
        ("cost", "unit_cost", "unit_cost"),
        ("price", "unit_price", "unit_price"),
    ],
    "stock_count": [
        ("product", "variant_id", "variant_id"),
        ("batch", "batch_no", "batch_no"),
        ("date", "count_date", "count_date"),
        ("quantity", "qty_base_unit", "qty_base_unit"),
    ],
    "price_history": [
        ("product", "variant_id", "variant_id"),
        ("date", "effective_date", "effective_date"),
        ("cost", "cost_price", "cost_price"),
        ("price", "selling_price", "selling_price"),
    ],
}
MONEY = {"cost", "price"}
STATED_ONLY = (("location", "location", "location"), ("expiry", "expiry_date", "expiry_date"))


@dataclass
class BenchmarkScore:
    business_id: str
    records: int = 0
    recovered: int = 0
    to_person: int = 0
    wrong_loaded: int = 0
    lost: int = 0
    bad_rows: int = 0
    bad_caught: int = 0
    bad_caught_right_reason: int = 0
    bad_let_in: int = 0
    bad_dropped: int = 0
    layout_rows: int = 0
    layout_skipped: int = 0
    layout_flagged: int = 0
    layout_loaded: int = 0
    loaded_not_in_key: int = 0
    wrong_fields: Counter = field(default_factory=Counter)
    to_person_reasons: Counter = field(default_factory=Counter)
    bad_reason_pairs: Counter = field(default_factory=Counter)
    examples: list[str] = field(default_factory=list)

    @property
    def rows(self) -> int:
        return self.records + self.bad_rows + self.layout_rows

    @property
    def wrong(self) -> int:
        return (
            self.wrong_loaded
            + self.lost
            + self.bad_let_in
            + self.bad_dropped
            + self.layout_loaded
            + self.loaded_not_in_key
        )

    def rate(self, n: int, of: int | None = None) -> str:
        of = self.records if of is None else of
        return f"{n:,} ({100 * n / of:.2f}%)" if of else f"{n:,}"

    def report(self) -> str:
        lines = [
            f"{self.business_id}: {self.rows:,} physical rows",
            f"  real records {self.records:,}: recovered {self.rate(self.recovered)}, "
            f"to a person {self.rate(self.to_person)}, loaded wrong {self.rate(self.wrong_loaded)}, "
            f"lost {self.rate(self.lost)}",
            f"  planted bad rows {self.bad_rows:,}: caught {self.rate(self.bad_caught, self.bad_rows)} "
            f"(true reason {self.bad_caught_right_reason:,}), let in {self.bad_let_in:,}, "
            f"dropped {self.bad_dropped:,}",
            f"  layout rows {self.layout_rows:,}: skipped {self.layout_skipped:,}, "
            f"flagged {self.layout_flagged:,}, loaded {self.layout_loaded:,}",
            f"  loaded rows the key does not list: {self.loaded_not_in_key:,}",
            f"  WRONG in total: {self.wrong:,}",
        ]
        if self.to_person_reasons:
            lines.append(
                "  why records went to a person: "
                + ", ".join(f"{r} {n:,}" for r, n in self.to_person_reasons.most_common())
            )
        if self.wrong_fields:
            lines.append(
                "  fields wrong on loaded records: "
                + ", ".join(f"{f} {n:,}" for f, n in self.wrong_fields.most_common())
            )
        lines += [f"  e.g. {e}" for e in self.examples[:10]]
        return "\n".join(lines)

    def as_dict(self) -> dict:
        d = asdict(self)
        for k in ("wrong_fields", "to_person_reasons"):
            d[k] = dict(getattr(self, k).most_common())
        d["bad_reason_pairs"] = {f"{a} -> {b}": n for (a, b), n in self.bad_reason_pairs.most_common()}
        d["rows"] = self.rows
        d["wrong"] = self.wrong
        return d


def _location_words() -> dict[str, str]:
    words = pd.read_csv(LOCATION_WORDS, dtype=str, keep_default_na=False)
    return dict(zip(words.alias.str.lower(), words.canonical, strict=True))


def _norm(v):
    if v is None or (isinstance(v, float) and pd.isna(v)) or v is pd.NaT or v == "":
        return None
    if isinstance(v, pd.Timestamp):
        return v.date()
    return v


def _equal(name: str, a, b) -> bool:
    a, b = _norm(a), _norm(b)
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, int | float) or isinstance(b, int | float):
        try:
            return abs(float(a) - float(b)) <= (0.005 if name in MONEY else 1e-6)
        except (TypeError, ValueError):
            return False
    return str(a) == str(b)


def _differences(table: str, got: dict, want: dict) -> list[str]:
    diffs = [n for n, g, w in FIELDS[table] if not _equal(n, got.get(g), want.get(w))]
    for n, g, w in STATED_ONLY:
        if _norm(got.get(g)) is not None and not _equal(n, got.get(g), want.get(w)):
            diffs.append(n)
    return diffs


def _key_records(folder: Path) -> dict[str, tuple[str, dict]]:
    """Answer-key id -> (table, record with batch numbers, expiry and location names in place of ids)."""
    batch = _read(folder, "batch")
    loc = _read(folder, "location")
    batch_no = dict(zip(batch.batch_id, batch.batch_no, strict=True)) if len(batch) else {}
    expiry = (
        dict(zip(batch.batch_id, pd.to_datetime(batch.expiry_date).dt.date, strict=True))
        if len(batch)
        else {}
    )
    loc_name = dict(zip(loc.location_id, loc.name, strict=True))
    out = {}
    for t in TABLES:
        df = _read(folder, t)
        for rec in df.to_dict("records"):
            for c in ("date", "count_date", "effective_date"):
                if rec.get(c):
                    rec[c] = pd.Timestamp(rec[c]).date()
            for c in ("qty_base_unit", "unit_cost", "unit_price", "cost_price", "selling_price"):
                if c in rec:
                    rec[c] = float(rec[c]) if rec[c] != "" else None
            b = rec.get("batch_id", "")
            rec["batch_no"] = batch_no.get(b) or None
            rec["expiry_date"] = expiry.get(b)
            rec["location"] = loc_name.get(rec.get("location_id", ""))
            out[rec[KEY_ID[t]]] = (t, rec)
    return out


def _engine_records(
    con, business_id: str, to_true: dict, places: dict
) -> dict[tuple, list[tuple[str, dict]]]:
    out: dict[tuple, list] = defaultdict(list)
    for t in TABLES:
        df = con.execute(
            f"SELECT f.rel_path, c.* FROM clean.{t} c "
            "JOIN bronze.file_read f USING (business_id, source_file_hash) WHERE c.business_id = ?",
            [business_id],
        ).fetchdf()
        for rec in df.to_dict("records"):
            rec["variant_id"] = to_true.get(rec.get("variant_id"))
            if "location" in rec and _norm(rec["location"]) is not None:
                written = " ".join(str(rec["location"]).split())
                rec["location"] = places.get(written.lower(), written)
            for c in ("date", "count_date", "effective_date", "expiry_date"):
                if c in rec and _norm(rec[c]) is not None:
                    rec[c] = pd.Timestamp(rec[c]).date()
            if "batch_no" in rec and _norm(rec["batch_no"]) is None:
                rec["batch_no"] = None
            out[(rec["rel_path"], rec["sheet"], int(rec["source_row"]))].append((t, rec))
    return out


def _one_to_one(con, business_id: str, stands_for: dict) -> dict:
    """A true product split over several engine products: only the one holding most rows counts as it.

    The rows on the others are on a second line for the same product in the report, so their product is
    wrong (it shows as None, never equal to the key)."""
    rows = Counter()
    for t in TABLES:
        rows.update(
            dict(
                con.execute(
                    f"SELECT variant_id, count(*) FROM clean.{t} WHERE business_id = ? GROUP BY 1",
                    [business_id],
                ).fetchall()
            )
        )
    keep: dict[str, str] = {}
    for vid, true in sorted(stands_for.items(), key=lambda kv: (-rows[kv[0]], str(kv[0]))):
        if true not in keep.values():
            keep[vid] = true
    return keep


def _judge_record(got: list[tuple[str, dict]], want: list[tuple[str, dict]]) -> list[str]:
    """Empty list when the engine's records from a row are exactly the key's; else what differs."""
    if len(got) != len(want):
        return [f"{len(got)} records for {len(want)}"]
    left = list(got)
    worst: list[str] = []
    for wt, w in want:
        best = None
        for i, (gt, g) in enumerate(left):
            d = ["record kind"] if gt != wt else _differences(wt, g, w)
            if best is None or len(d) < len(best[1]):
                best = (i, d)
        i, d = best
        left.pop(i)
        worst += d
    return sorted(set(worst))


def score_benchmark(con: duckdb.DuckDBPyConnection, business_id: str, answer_keys: Path) -> BenchmarkScore:
    keys = Path(answer_keys)
    folder = keys / business_id
    truth = pd.read_csv(folder / "row_truth.csv", dtype=str, keep_default_na=False)
    key = _key_records(folder)
    to_true = _one_to_one(con, business_id, _engine_to_true(con, business_id, keys)[0])
    loaded = _engine_records(con, business_id, to_true, _location_words())

    flagged: dict[tuple, list[str]] = {}
    whole_file: dict[str, list[str]] = {}
    for rel, sheet, row, reasons in con.execute(
        "SELECT rel_path, sheet, source_row, reasons FROM ops.review_queue WHERE business_id = ?",
        [business_id],
    ).fetchall():
        if row == 0:
            whole_file[rel] = list(reasons)
        else:
            flagged[(rel, sheet, int(row))] = list(reasons)
    skipped = {
        (rel, sheet, int(row)): reason
        for rel, sheet, row, reason in con.execute(
            "SELECT f.rel_path, s.sheet, s.source_row, s.reason FROM ops.skipped_row s "
            "JOIN bronze.file_read f USING (business_id, source_file_hash) "
            "WHERE s.business_id = ? AND s.reason <> 'replaced_by_newer_version'",
            [business_id],
        ).fetchall()
    }

    sc = BenchmarkScore(business_id)
    for rel, sheet, row, kind, reason, ids in zip(
        truth.rel_path,
        truth.sheet,
        truth.row.astype(int),
        truth.kind,
        truth.reason,
        truth.target_ids,
        strict=True,
    ):
        at = (rel, sheet, row)
        reasons = flagged.get(at) or whole_file.get(rel)
        if at in loaded:
            outcome = "loaded"
        elif reasons is not None:
            outcome = "flagged"
        elif at in skipped:
            outcome = "skipped"
        else:
            outcome = "none"

        if kind == "data":
            sc.records += 1
            if outcome == "loaded":
                diffs = _judge_record(loaded[at], [key[i] for i in ids.split("|") if i in key])
                if diffs:
                    sc.wrong_loaded += 1
                    sc.wrong_fields.update(diffs)
                    sc.examples.append(f"{rel} / {sheet} row {row}: loaded with wrong {', '.join(diffs)}")
                else:
                    sc.recovered += 1
            elif outcome == "flagged":
                sc.to_person += 1
                sc.to_person_reasons.update(sorted(set(reasons)))
            else:
                sc.lost += 1
                sc.examples.append(f"{rel} / {sheet} row {row}: real record {outcome}")
        elif kind == "broken":
            sc.bad_rows += 1
            if outcome == "flagged":
                sc.bad_caught += 1
                sc.bad_caught_right_reason += reason in reasons
                sc.bad_reason_pairs[(reason, "|".join(sorted(set(reasons))))] += 1
            elif outcome == "loaded":
                sc.bad_let_in += 1
                sc.examples.append(f"{rel} / {sheet} row {row}: bad row ({reason}) loaded")
            else:
                sc.bad_dropped += 1
                sc.examples.append(f"{rel} / {sheet} row {row}: bad row ({reason}) {outcome}")
        else:
            sc.layout_rows += 1
            if outcome == "skipped":
                sc.layout_skipped += 1
            elif outcome == "flagged":
                sc.layout_flagged += 1
            else:
                sc.layout_loaded += 1
                sc.examples.append(f"{rel} / {sheet} row {row}: {reason} line {outcome}")
    listed = set(zip(truth.rel_path, truth.sheet, truth.row.astype(int), strict=True))
    for at in sorted(set(loaded) - listed):
        sc.loaded_not_in_key += 1
        sc.examples.append(f"{at[0]} / {at[1]} row {at[2]}: loaded but not a row of the file in the key")
    return sc


def write_results(scores: list[BenchmarkScore], extra: dict, out_file: Path) -> None:
    out_file.parent.mkdir(parents=True, exist_ok=True)
    payload = {**extra, "businesses": [s.as_dict() for s in scores]}
    out_file.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
