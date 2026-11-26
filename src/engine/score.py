"""Score product matching against a business's answer key (Phase 6; Phase 10 reuses it).

Every silver record of a real data row has a true product: row_truth.csv gives the row's target IDs,
the answer key's stock_movement / stock_count / price_history give each target's variant_id. The
engine's products have their own IDs, so each engine product stands for the true product most of its
rows belong to. Then:

  rows       precision = rows matched to the right product / rows the engine matched on its own
             recall    = rows matched to the right product / all rows with a true product
             (rows waiting for a person, or flagged as not on the list, are not matched)
  spellings  the same, counting each written name (with its product code, if any) once
  pairs      over spellings: two spellings the engine put in one product should be one true product
             (precision), and two spellings of one true product should be put together (recall).
             This catches merges and splits that the per-row view can hide.
  merges     engine products holding rows of more than one true product (e.g. two sizes): must be 0
  splits     true products spread over more than one engine product

The answer key is read from disk; nothing here changes the warehouse.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from itertools import combinations
from pathlib import Path

import duckdb
import pandas as pd

TABLES = ("stock_movement", "stock_count", "price_history")


@dataclass
class Rate:
    hit: int = 0
    of: int = 0

    @property
    def value(self) -> float:
        return self.hit / self.of if self.of else 1.0

    def __str__(self) -> str:
        return f"{self.value:.4f} ({self.hit}/{self.of})"


@dataclass
class ProductScore:
    business_id: str
    rows: int = 0
    rows_matched: int = 0
    rows_review: int = 0
    rows_unlisted: int = 0
    row_precision: Rate = field(default_factory=Rate)
    row_recall: Rate = field(default_factory=Rate)
    spelling_precision: Rate = field(default_factory=Rate)
    spelling_recall: Rate = field(default_factory=Rate)
    spellings_review: int = 0
    pair_precision: Rate = field(default_factory=Rate)
    pair_recall: Rate = field(default_factory=Rate)
    merges: list[str] = field(default_factory=list)
    splits: list[str] = field(default_factory=list)
    wrong: list[tuple[str, str, str, str, int]] = field(default_factory=list)
    missing_from_silver: int = 0

    def report(self) -> str:
        lines = [
            f"{self.business_id}: {self.rows} rows with a true product; matched {self.rows_matched}, "
            f"waiting for a person {self.rows_review}, not on the list {self.rows_unlisted}",
            f"  rows       precision {self.row_precision}  recall {self.row_recall}",
            f"  spellings  precision {self.spelling_precision}  recall {self.spelling_recall}  "
            f"waiting {self.spellings_review}",
            f"  pairs      precision {self.pair_precision}  recall {self.pair_recall}",
            f"  merges {len(self.merges)}  splits {len(self.splits)}  "
            f"data rows not in silver {self.missing_from_silver}",
        ]
        lines += [f"  MERGE {m}" for m in self.merges]
        lines += [f"  split {s}" for s in self.splits]
        lines += [
            f"  WRONG {n!r} (code {c}) -> {got}, truly {want} ({k} rows)" for n, c, got, want, k in self.wrong
        ]
        return "\n".join(lines)


def _truth(keys: Path, business_id: str) -> tuple[dict[tuple, str], dict[str, str]]:
    folder = keys / business_id
    variant: dict[str, str] = {}
    for t in TABLES:
        df = pd.read_csv(folder / f"{t}.csv", dtype=str, keep_default_na=False)
        variant.update(zip(df.iloc[:, 0], df.variant_id, strict=True))
    item = pd.read_csv(folder / "item.csv", dtype=str, keep_default_na=False)
    var = pd.read_csv(folder / "item_variant.csv", dtype=str, keep_default_na=False)
    names = dict(
        zip(var.variant_id, var.item_id.map(dict(zip(item.item_id, item.name, strict=True))), strict=True)
    )
    truth = pd.read_csv(folder / "row_truth.csv", dtype=str, keep_default_na=False)
    out: dict[tuple, str] = {}
    for rel, sheet, row, ids in zip(truth.rel_path, truth.sheet, truth.row, truth.target_ids, strict=True):
        vs = {variant[i] for i in ids.split("|") if i in variant}
        if len(vs) == 1:
            out[(rel, sheet, int(row))] = vs.pop()
    return out, names


def score_products(con: duckdb.DuckDBPyConnection, business_id: str, answer_keys: Path) -> ProductScore:
    truth, true_names = _truth(Path(answer_keys), business_id)
    engine_names = dict(
        con.execute(
            "SELECT variant_id, name FROM silver.product WHERE business_id = ?", [business_id]
        ).fetchall()
    )
    union = " UNION ALL ".join(
        f"SELECT f.rel_path, s.sheet, s.source_row, s.item_name, "
        f"{'s.product_code' if t == 'stock_movement' else 'NULL'} AS product_code, "
        f"s.variant_id, s.product_status FROM silver.{t} s "
        f"JOIN bronze.file_read f USING (business_id, source_file_hash) WHERE s.business_id = $b"
        for t in TABLES
    )
    recs = con.execute(f"SELECT DISTINCT * FROM ({union})", {"b": business_id}).fetchall()
    sc = ProductScore(business_id)
    seen_rows = set()
    scored = []
    for rel, sheet, row, name, code, vid, status in recs:
        want = truth.get((rel, sheet, row))
        if want is None or not name:
            continue
        seen_rows.add((rel, sheet, row))
        scored.append(
            (
                name.strip(),
                (code or "").strip().upper() or None,
                vid if status == "matched" else None,
                status,
                want,
            )
        )
    sc.missing_from_silver = len(set(truth) - seen_rows)

    stands_for: dict[str, str] = {}
    by_engine: dict[str, Counter] = defaultdict(Counter)
    for _, _, vid, _, want in scored:
        if vid:
            by_engine[vid][want] += 1
    for vid, c in by_engine.items():
        stands_for[vid] = c.most_common(1)[0][0]
        if len(c) > 1:
            parts = ", ".join(f"{true_names.get(v, v)} {n}" for v, n in c.most_common())
            sc.merges.append(f"{engine_names.get(vid, vid)}: {parts}")
    by_true: dict[str, set] = defaultdict(set)
    for vid, want in stands_for.items():
        by_true[want].add(vid)
    for want, vids in sorted(by_true.items()):
        if len(vids) > 1:
            sc.splits.append(
                f"{true_names.get(want, want)}: {', '.join(sorted(engine_names.get(v, v) for v in vids))}"
            )

    sc.rows = len(scored)
    spell: dict[tuple, tuple[str | None, str | None, Counter]] = {}
    for name, code, vid, status, want in scored:
        sc.rows_matched += vid is not None
        sc.rows_review += status == "review"
        sc.rows_unlisted += status == "unlisted"
        right = vid is not None and stands_for[vid] == want
        sc.row_precision.of += vid is not None
        sc.row_precision.hit += right
        sc.row_recall.of += 1
        sc.row_recall.hit += right
        key = (name, code)
        if key not in spell:
            spell[key] = (vid, status, Counter())
        spell[key][2][want] += 1

    wrong = Counter()
    for (name, code), (vid, status, wants) in spell.items():
        want = wants.most_common(1)[0][0]
        right = vid is not None and stands_for[vid] == want
        sc.spelling_precision.of += vid is not None
        sc.spelling_precision.hit += right
        sc.spelling_recall.of += 1
        sc.spelling_recall.hit += right
        sc.spellings_review += status == "review"
        if vid is not None and not right:
            wrong[(name, code or "", engine_names.get(vid, vid), true_names.get(want, want))] += sum(
                wants.values()
            )
    sc.wrong = [(*k, n) for k, n in wrong.most_common()][:50]

    items = [(vid, wants.most_common(1)[0][0]) for vid, _, wants in spell.values()]
    for (va, ta), (vb, tb) in combinations(items, 2):
        same_engine = va is not None and va == vb
        same_true = ta == tb
        if same_engine:
            sc.pair_precision.of += 1
            sc.pair_precision.hit += same_true
        if same_true:
            sc.pair_recall.of += 1
            sc.pair_recall.hit += same_engine
    return sc
