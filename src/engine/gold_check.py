"""Check gold (the dbt models) against a business's answer key (Phase 7; Phase 10 reuses it).

The answer key's stock_movement, stock_count and price_history are the true clean tables. Everything gold
calculates is rebuilt here from them in pandas, by a second, independent route (no SQL, no dbt), and
compared with what gold holds:

  rows        every answer-key row is reached by a clean row, and every clean row by an answer-key row
              (row_truth.csv says which source rows are data; the deliberately broken rows have no
              target, so they are not in the key and not in clean: nothing is allowed for)
  products    each engine product stands for the true product most of its clean rows belong to (as in
              score.py); it must be one-to-one
  history     the movements, as a multiset of (product, batch, date, type, qty, cost, price); where gold
              has a location it must be the key's location
  on hand     stock on hand per product and batch
  gaps        counted vs calculated for every count, including counts a batch is missing from
  value       cost value of stock on hand
  low stock, items near expiry

Every comparison is exact (quantities to 1e-9, money to the kobo). Nothing is loosened. Reads only; the
answer key comes from disk, gold from the warehouse.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import duckdb
import pandas as pd

from engine.score import TABLES, _truth

# The same rules the dbt project holds as vars (dbt_project.yml).
LOW_STOCK_COVER_DAYS = 14
SALES_WINDOW_DAYS = 90
EXPIRY_WINDOW_DAYS = 90
EPS = 1e-9


@dataclass
class Check:
    name: str
    expected: int
    got: int
    differences: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.differences and self.expected == self.got


@dataclass
class GoldScore:
    business_id: str
    checks: list[Check] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(c.ok for c in self.checks)

    def report(self) -> str:
        lines = [f"{self.business_id}: {'ALL MATCH' if self.ok else 'DIFFERENCES'}"]
        for c in self.checks:
            mark = "ok  " if c.ok else "FAIL"
            lines.append(f"  {mark} {c.name:<14} key {c.expected:>6}  gold {c.got:>6}")
            lines += [f"       {d}" for d in c.differences[:8]]
            if len(c.differences) > 8:
                lines.append(f"       ... {len(c.differences) - 8} more")
        lines += [f"  note: {n}" for n in self.notes]
        return "\n".join(lines)


def _read(folder: Path, name: str) -> pd.DataFrame:
    path = folder / f"{name}.csv"
    if not path.exists() or path.stat().st_size < 5:
        return pd.DataFrame()
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def _num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s.replace("", None), errors="coerce")


def _same(a, b, eps: float = EPS) -> bool:
    if pd.isna(a) and pd.isna(b):
        return True
    if pd.isna(a) or pd.isna(b):
        return False
    return abs(float(a) - float(b)) <= eps


def _compare(name: str, want: dict, got: dict, eps: float = EPS) -> Check:
    """Compare two {key: tuple of numbers or strings} maps; every difference is listed."""
    diffs = []
    for k in sorted(set(want) | set(got), key=str):
        w, g = want.get(k), got.get(k)
        if w is None:
            diffs.append(f"{k}: only in gold {g}")
        elif g is None:
            diffs.append(f"{k}: only in key {w}")
        elif not all(
            _same(x, y, eps) if isinstance(x, int | float) or x is None else x == y
            for x, y in zip(w, g, strict=True)
        ):
            diffs.append(f"{k}: key {w} gold {g}")
    return Check(name, len(want), len(got), diffs)


def _engine_to_true(con: duckdb.DuckDBPyConnection, business_id: str, keys: Path) -> tuple[dict, dict, dict]:
    """Engine product -> the true product most of its clean rows belong to; also the row coverage."""
    truth_variant, _ = _truth(keys, business_id)
    truth = pd.read_csv(keys / business_id / "row_truth.csv", dtype=str, keep_default_na=False)
    data = truth[truth.kind == "data"]
    targets = {
        (r, s, int(n)): ids.split("|")
        for r, s, n, ids in zip(data.rel_path, data.sheet, data.row, data.target_ids, strict=True)
    }
    clean_rows = []
    for t in TABLES:
        clean_rows += con.execute(
            f"SELECT f.rel_path, c.sheet, c.source_row, c.variant_id, '{t}' FROM clean.{t} c "
            "JOIN bronze.file_read f USING (business_id, source_file_hash) WHERE c.business_id = ?",
            [business_id],
        ).fetchall()
    votes: dict[str, Counter] = defaultdict(Counter)
    reached: set[str] = set()
    clean_without_key = 0
    seen = set()
    for rel, sheet, row, vid, _ in clean_rows:
        ids = targets.get((rel, sheet, row))
        if ids is None:
            clean_without_key += 1
            continue
        seen.add((rel, sheet, row, vid))
        reached.update(ids)
        if (rel, sheet, row) in truth_variant:
            votes[vid][truth_variant[(rel, sheet, row)]] += 1
    stands_for = {v: c.most_common(1)[0][0] for v, c in votes.items()}
    merges = [v for v, c in votes.items() if len(c) > 1]
    coverage = {"reached": reached, "clean_without_key": clean_without_key, "merges": merges}
    return stands_for, coverage, targets


def check_gold(con: duckdb.DuckDBPyConnection, business_id: str, answer_keys: Path) -> GoldScore:
    keys = Path(answer_keys)
    folder = keys / business_id
    score = GoldScore(business_id)
    stands_for, cover, _ = _engine_to_true(con, business_id, keys)

    # --- the true tables, with batch numbers and location names in place of ids
    mv = _read(folder, "stock_movement")
    ct = _read(folder, "stock_count")
    ph = _read(folder, "price_history")
    batch = _read(folder, "batch")
    loc = _read(folder, "location")
    batch_no = dict(zip(batch.batch_id, batch.batch_no, strict=True)) if len(batch) else {}
    batch_exp = dict(zip(batch.batch_id, batch.expiry_date, strict=True)) if len(batch) else {}
    loc_name = dict(zip(loc.location_id, loc.name, strict=True))
    mv["batch_no"] = mv.batch_id.map(batch_no).astype(object).fillna("")
    ct["batch_no"] = ct.batch_id.map(batch_no).astype(object).fillna("")
    mv["date"] = pd.to_datetime(mv.date)
    ct["count_date"] = pd.to_datetime(ct.count_date)
    ph["effective_date"] = pd.to_datetime(ph.effective_date)
    for df, cols in (
        (mv, ["qty_base_unit", "unit_cost", "unit_price"]),
        (ph, ["cost_price", "selling_price"]),
        (ct, ["qty_base_unit"]),
    ):
        for c in cols:
            df[c] = _num(df[c])

    # --- rows: nothing in the key is missing from clean, nothing in clean is outside the key
    key_ids = set(mv.movement_id) | set(ct.count_id) | set(ph.price_id)
    missing = key_ids - cover["reached"]
    score.checks.append(
        Check(
            "rows",
            len(key_ids),
            len(key_ids) - len(missing) + cover["clean_without_key"],
            (
                [f"{len(missing)} answer-key rows not reached by any clean row, e.g. {sorted(missing)[:3]}"]
                if missing
                else []
            )
            + (
                [f"{cover['clean_without_key']} clean rows are not data rows in the key"]
                if cover["clean_without_key"]
                else []
            )
            + (
                [f"engine products holding more than one true product: {cover['merges']}"]
                if cover["merges"]
                else []
            ),
        )
    )
    in_dim = {
        v
        for (v,) in con.execute(
            "SELECT variant_id FROM gold.dim_product WHERE business_id = ?", [business_id]
        ).fetchall()
    }
    used = {
        v
        for (v,) in con.execute(
            "SELECT DISTINCT variant_id FROM ("
            "SELECT variant_id FROM clean.stock_movement WHERE business_id = $b "
            "UNION ALL SELECT variant_id FROM clean.stock_count WHERE business_id = $b "
            "UNION ALL SELECT variant_id FROM clean.price_history WHERE business_id = $b)",
            {"b": business_id},
        ).fetchall()
    }
    problems = []
    if len(set(stands_for.values())) != len(stands_for):
        problems.append("two engine products stand for one true product (split)")
    if used - set(stands_for) or used - in_dim:
        problems.append("a product used in clean has no true product or no dim_product row")
    score.checks.append(Check("products", len(used), len(stands_for), problems))
    to_true = {v: t for v, t in stands_for.items()}

    def gold(sql: str, **kw) -> pd.DataFrame:
        df = con.execute(sql, {"b": business_id, **kw}).fetchdf()
        if "variant_id" in df:
            df["variant_id"] = df.variant_id.map(to_true)
        return df

    # --- movement history: multiset of rows
    g = gold(
        "SELECT p.variant_id, m.batch_no, m.movement_date AS date, m.movement_type AS type, "
        "m.qty_base_unit AS qty, "
        "m.unit_cost, m.unit_price, l.location_name FROM gold.fct_stock_movement m "
        "JOIN gold.dim_product p USING (product_key) LEFT JOIN gold.dim_location l USING (location_key) "
        "WHERE m.business_id = $b"
    )
    want_rows = Counter(
        (
            r.variant_id,
            r.batch_no,
            r.date.date(),
            r.type,
            round(r.qty_base_unit, 6),
            None if pd.isna(r.unit_cost) else round(r.unit_cost, 2),
            None if pd.isna(r.unit_price) else round(r.unit_price, 2),
        )
        for r in mv.itertuples()
    )
    got_rows = Counter(
        (
            r.variant_id,
            r.batch_no,
            pd.Timestamp(r.date).date(),
            r.type,
            round(r.qty, 6),
            None if pd.isna(r.unit_cost) else round(r.unit_cost, 2),
            None if pd.isna(r.unit_price) else round(r.unit_price, 2),
        )
        for r in g.itertuples()
    )
    diffs = [
        f"key {k} x{want_rows[k]}, gold x{got_rows.get(k, 0)}"
        for k in want_rows
        if want_rows[k] != got_rows.get(k, 0)
    ]
    diffs += [f"only in gold {k}" for k in got_rows if k not in want_rows]
    # a location gold states must be the key's (sales, purchases and adjustments carry none in the files)
    key_loc = Counter(
        (r.variant_id, r.date.date(), r.type, round(r.qty_base_unit, 6), loc_name.get(r.location_id))
        for r in mv.itertuples()
    )
    got_loc = Counter(
        (r.variant_id, pd.Timestamp(r.date).date(), r.type, round(r.qty, 6), r.location_name)
        for r in g.itertuples()
        if isinstance(r.location_name, str)
    )
    bad_loc = sum(max(0, n - key_loc.get(k, 0)) for k, n in got_loc.items())
    if bad_loc:
        diffs.append(f"{bad_loc} gold movements state a location the key does not")
    score.checks.append(Check("history", len(mv), len(g), diffs))
    score.notes.append(
        f"{int(g.location_name.isna().sum())} of {len(g)} movements have no location in gold: the files "
        "do not say where a sale, purchase or adjustment happened, so none is invented"
    )

    # --- as-of date, last count and movements per product and batch (the independent calculation)
    as_of = max(mv.date.max(), ct.count_date.max())
    group_cols = ["variant_id", "batch_no"]
    counts = (
        ct.groupby([*group_cols, "count_date"], as_index=False).qty_base_unit.sum().sort_values("count_date")
    )
    mv_by_key = {k: g_.sort_values("date") for k, g_ in mv.groupby(group_cols)}
    count_by_key = {k: g_ for k, g_ in counts.groupby(group_cols)}
    all_keys = set(mv_by_key) | set(count_by_key)

    def moves(key, after, upto) -> float:
        m = mv_by_key.get(key)
        if m is None:
            return 0.0
        sel = (m.date <= upto) if after is None else ((m.date > after) & (m.date <= upto))
        return float(m[sel].qty_base_unit.sum())

    soh = {}
    for key in all_keys:
        c = count_by_key.get(key)
        c = c[c.count_date <= as_of] if c is not None else None
        if c is not None and len(c):
            last = c.iloc[-1]
            soh[key] = (
                float(last.qty_base_unit),
                last.count_date,
                last.qty_base_unit + moves(key, last.count_date, as_of),
            )
        else:
            soh[key] = (None, None, moves(key, None, as_of))
    gs = gold(
        "SELECT p.variant_id, s.batch_no, s.last_count_qty, s.last_count_date, s.calculated_qty "
        "FROM gold.stock_on_hand s JOIN gold.dim_product p USING (product_key) WHERE s.business_id = $b"
    )
    score.checks.append(
        _compare(
            "on hand",
            {k: (v[0], str(v[1].date()) if v[1] is not None else None, v[2]) for k, v in soh.items()},
            {
                (r.variant_id, r.batch_no): (
                    None if pd.isna(r.last_count_qty) else r.last_count_qty,
                    None if pd.isna(r.last_count_date) else str(pd.Timestamp(r.last_count_date).date()),
                    r.calculated_qty,
                )
                for r in gs.itertuples()
            },
        )
    )

    # --- gaps: counted vs calculated for each count, and counts a tracked batch is missing from
    days_of_product = {v: set(g_.count_date) for v, g_ in counts.groupby("variant_id")}
    want_gaps = {}
    for key, c in count_by_key.items():
        c = c.reset_index(drop=True)
        for i, r in c.iterrows():
            if i == 0:
                want_gaps[(*key, str(r.count_date.date()))] = (r.qty_base_unit, None, None, "first_count")
                continue
            p = c.iloc[i - 1]
            calc = p.qty_base_unit + moves(key, p.count_date, r.count_date)
            gap = r.qty_base_unit - calc
            status = "matched" if abs(gap) <= EPS else ("short" if gap < 0 else "over")
            want_gaps[(*key, str(r.count_date.date()))] = (r.qty_base_unit, calc, gap, status)
        on = set(c.count_date)
        for d in sorted(days_of_product[key[0]]):
            if d > c.count_date.iloc[0] and d not in on:
                p = c[c.count_date < d].iloc[-1]
                calc = p.qty_base_unit + moves(key, p.count_date, d)
                if abs(calc) > EPS:
                    want_gaps[(*key, str(pd.Timestamp(d).date()))] = (None, calc, None, "not_counted")
    gg = gold(
        "SELECT p.variant_id, c.batch_no, c.count_date, c.counted_qty, c.calculated_qty, "
        "c.gap_qty, c.gap_status "
        "FROM gold.count_gaps c JOIN gold.dim_product p USING (product_key) WHERE c.business_id = $b"
    )
    score.checks.append(
        _compare(
            "gaps",
            want_gaps,
            {
                (r.variant_id, r.batch_no, str(pd.Timestamp(r.count_date).date())): (
                    None if pd.isna(r.counted_qty) else r.counted_qty,
                    None if pd.isna(r.calculated_qty) else r.calculated_qty,
                    None if pd.isna(r.gap_qty) else r.gap_qty,
                    r.gap_status,
                )
                for r in gg.itertuples()
            },
        )
    )
    shorts = [v for v in want_gaps.values() if v[3] in ("short", "over", "not_counted")]
    score.notes.append(
        f"{len(shorts)} counts disagree with the calculated stock in the key itself "
        f"(net {sum(v[2] for v in shorts if v[2] is not None):g}); gold shows each one"
    )

    # --- value: latest price-list cost on or before the as-of date, else the last purchase cost
    pl = ph.sort_values("effective_date")
    purchases = mv[mv.type == "purchase"]
    purchases = (
        purchases[purchases.unit_cost.notna()]
        .groupby(["variant_id", "date"], as_index=False)
        .unit_cost.mean()
    )
    want_val = {}
    for key, (_, _, qty) in soh.items():
        v = key[0]
        p = pl[(pl.variant_id == v) & (pl.effective_date <= as_of)]
        cost = p.iloc[-1].cost_price if len(p) else None
        if cost is None or pd.isna(cost):
            q = purchases[(purchases.variant_id == v) & (purchases.date <= as_of)].sort_values("date")
            cost = q.iloc[-1].unit_cost if len(q) else None
        want_val[key] = (qty, None if cost is None else qty * cost)
    gv = gold(
        "SELECT p.variant_id, s.batch_no, s.calculated_qty, s.cost_value FROM gold.stock_value s "
        "JOIN gold.dim_product p USING (product_key) WHERE s.business_id = $b"
    )
    score.checks.append(
        _compare(
            "value",
            want_val,
            {
                (r.variant_id, r.batch_no): (
                    r.calculated_qty,
                    None if pd.isna(r.cost_value) else r.cost_value,
                )
                for r in gv.itertuples()
            },
            eps=0.005,
        )
    )

    # --- low stock: product level
    per_product: dict[str, float] = defaultdict(float)
    for (v, _), (_, _, qty) in soh.items():
        per_product[v] += qty
    window = mv[
        (mv.type == "sale") & (mv.date > as_of - pd.Timedelta(days=SALES_WINDOW_DAYS)) & (mv.date <= as_of)
    ]
    sold = (-window.groupby("variant_id").qty_base_unit.sum()).to_dict()
    want_low = {}
    for v, qty in per_product.items():
        s = sold.get(v, 0.0)
        if s > 0 and (qty <= 0 or qty / (s / SALES_WINDOW_DAYS) < LOW_STOCK_COVER_DAYS):
            want_low[(v,)] = (qty, "out_of_stock" if qty <= 0 else "low")
    gl = gold(
        "SELECT p.variant_id, l.qty_on_hand, l.status FROM gold.low_stock l "
        "JOIN gold.dim_product p USING (product_key) WHERE l.business_id = $b"
    )
    score.checks.append(
        _compare("low stock", want_low, {(r.variant_id,): (r.qty_on_hand, r.status) for r in gl.itertuples()})
    )

    # --- items near expiry
    expiry = {
        (r.variant_id, r.batch_no): pd.Timestamp(batch_exp[r.batch_id])
        for r in ct.itertuples()
        if r.batch_id in batch_exp
    }
    expiry.update(
        {
            (r.variant_id, r.batch_no): pd.Timestamp(batch_exp[r.batch_id])
            for r in mv.itertuples()
            if r.batch_id in batch_exp
        }
    )
    want_exp = {}
    for key, (_, _, qty) in soh.items():
        e = expiry.get(key)
        if e is not None and qty > 0 and e <= as_of + pd.Timedelta(days=EXPIRY_WINDOW_DAYS):
            want_exp[key] = ((e - as_of).days, qty, "expired" if e < as_of else "near_expiry")
    ge = gold(
        "SELECT p.variant_id, e.batch_no, e.days_to_expiry, e.qty_on_hand, e.status "
        "FROM gold.items_near_expiry e "
        "JOIN gold.dim_product p USING (product_key) WHERE e.business_id = $b"
    )
    score.checks.append(
        _compare(
            "near expiry",
            want_exp,
            {
                (r.variant_id, r.batch_no): (int(r.days_to_expiry), r.qty_on_hand, r.status)
                for r in ge.itertuples()
            },
        )
    )
    return score
