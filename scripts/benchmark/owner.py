"""A perfectly informed owner answering a business's review file, from the answer key only.

Used to score "after the owner answers": every answer comes from the generator's answer key (which
field each heading is, which unit each word is, which product each spelling is, how many pieces are in
a box), never from reading the files, so the person running the benchmark cannot tune the answers.
Questions the key cannot answer (a junk name's box size) are left blank, as an owner would.

    python -m uv run python scripts/benchmark/owner.py <data root> <business id>

Prints how many questions were answered and how many of the engine's proposals were right.
"""

from __future__ import annotations

import sys
from collections import Counter, defaultdict

import duckdb
import pandas as pd

ENGINE_FIELD = {
    "unit_price": "price",
    "selling_price": "price",
    "amount": "line_total",
    "total_cost": "line_total",
    "unit_cost": "cost",
    "cost_price": "cost",
}
MOVEMENT_KIND = {"waste": "adjustment"}
TABLES = ("stock_movement", "stock_count", "price_history")


def _read(path):
    try:
        return pd.read_csv(path, dtype=str, keep_default_na=False)
    except (FileNotFoundError, pd.errors.EmptyDataError):
        return pd.DataFrame()


def _norm(text: str) -> str:
    return " ".join(str(text).lower().replace(".", " ").split())


def main(root: str, bid: str) -> None:
    keys = f"{root}/answer_keys/{bid}"
    path = f"{root}/review/{bid}/mapping_review.csv"
    df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    truth = _read(f"{keys}/row_truth.csv")
    truth["row"] = truth.row.astype(int)
    heads = _read(f"{keys}/header_truth.csv")
    header_field = defaultdict(set)
    for h, f in zip(heads.header, heads.field, strict=True):
        header_field[_norm(h)].add(ENGINE_FIELD.get(f, f))
    units = _read(f"{keys}/unit_truth.csv")
    unit_of = defaultdict(set)
    for w, u in zip(units.word, units.unit, strict=True):
        unit_of[_norm(w)].add(u)

    item = _read(f"{keys}/item.csv")
    names = dict(zip(item.item_id, item.name, strict=True))
    var = _read(f"{keys}/item_variant.csv")
    item_of_variant = dict(zip(var.variant_id, var.item_id, strict=True))
    conv = _read(f"{keys}/unit_conversion.csv")
    target: dict[str, tuple[str, dict]] = {}
    for t in TABLES:
        k = _read(f"{keys}/{t}.csv")
        for rec in k.to_dict("records"):
            target[rec[k.columns[0]]] = (t, rec)

    def row_item(ids: str) -> str | None:
        first = ids.split("|")[0] if ids else ""
        return item_of_variant.get(target[first][1]["variant_id"]) if first in target else None

    data = truth[truth.kind == "data"]
    written_item: dict[str, Counter] = defaultdict(Counter)
    at_item: dict[tuple, str] = {}
    for rel, sheet, row, w, ids in zip(
        data.rel_path, data.sheet, data.row, data.written_item, data.target_ids, strict=True
    ):
        it = row_item(ids)
        if it:
            at_item[(rel, sheet, row)] = it
            if w:
                written_item[" ".join(w.split()).lower()][it] += 1
    heads_written = truth[(truth.kind == "skip") & (truth.reason == "header")]
    header_rows: dict[tuple, int] = {}
    for rel, sheet, row in zip(heads_written.rel_path, heads_written.sheet, heads_written.row, strict=True):
        header_rows[(rel, sheet)] = min(row, header_rows.get((rel, sheet), row))

    def kind_of(rel: str, sheet: str) -> str | None:
        rows = data[(data.rel_path == rel) & ((data.sheet == sheet) | (sheet == ""))]
        kinds = Counter()
        for ids in rows.target_ids:
            for i in ids.split("|"):
                if i in target:
                    t, rec = target[i]
                    kinds[
                        MOVEMENT_KIND.get(rec.get("type"), rec.get("type")) if t == "stock_movement" else t
                    ] += 1
        return kinds.most_common(1)[0][0] if kinds else None

    def true_item(written: str) -> str | None:
        c = written_item.get(" ".join(written.split()).lower())
        return c.most_common(1)[0][0] if c else None

    code_item: dict[str, Counter] = defaultdict(Counter)
    con = duckdb.connect(f"{root}/warehouse/engine.duckdb", read_only=True)
    for rel, sheet, row, code in con.execute(
        "SELECT f.rel_path, s.sheet, s.source_row, upper(trim(s.product_code)) FROM silver.stock_movement s "
        "JOIN bronze.file_read f USING (business_id, source_file_hash) "
        "WHERE s.business_id = ? AND s.product_code IS NOT NULL",
        [bid],
    ).fetchall():
        if (rel, sheet, row) in at_item:
            code_item[code][at_item[(rel, sheet, row)]] += 1
    con.close()

    for i, r in df.iterrows():
        if r.decision.strip():
            continue
        answer = ""
        if r.decision_type == "kind":
            answer = kind_of(r.file, r.sheet) or ""
        elif r.decision_type == "column":
            fields = header_field.get(_norm(r.subject), set())
            answer = next(iter(fields)) if len(fields) == 1 else ("none" if not fields else "")
        elif r.decision_type == "header_row":
            proposed_row = int(r.subject.split(":")[0].split()[1])
            answer = "yes" if header_rows.get((r.file, r.sheet)) == proposed_row else "no"
        elif r.decision_type == "unit_word":
            u = unit_of.get(_norm(r.decision_key), set())
            answer = sorted(u)[0] if u else "none"
        elif r.decision_type == "product_match":
            it = true_item(r.subject)
            answer = names[it] if it else "none"
        elif r.decision_type == "product_code":
            c = code_item.get(r.subject.split()[1])
            answer = names[c.most_common(1)[0][0]] if c else ""
        elif r.decision_type == "unit_factor":
            written, unit = r.subject.rsplit(" / ", 1)
            it = true_item(written)
            unit_name = sorted(unit_of.get(_norm(unit), {_norm(unit)}))[0]
            f = conv[(conv.item_id == it) & (conv.from_unit == unit_name)] if it and len(conv) else []
            answer = str(int(float(f.factor.iloc[0]))) if len(f) else ""
        df.at[i, "decision"] = answer
    df.to_csv(path, index=False, encoding="utf-8-sig")
    answered = df[df.decision != ""]
    proposed = answered[answered.proposed != ""]
    right = (proposed.decision.str.lower() == proposed.proposed.str.lower()) | (proposed.decision == "yes")
    print(
        f"{bid}: answered {len(answered)} of {len(df)}; "
        f"proposals right {int(right.sum())} of {len(proposed)}; "
        f"by type {answered.decision_type.value_counts().to_dict()}"
    )


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
