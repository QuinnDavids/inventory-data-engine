"""Write a business's true history out as the messy files a real owner would keep."""

from __future__ import annotations

import random
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from generator.catalog import ItemSpec
from generator.profiles import MessProfile
from generator.render import (
    RowLog,
    SheetBuilder,
    render_delimited,
    render_docx,
    render_pdf,
    render_xls,
    render_xlsx,
    set_mtime,
)
from generator.simulate import Truth, month_end

UNKNOWN_ITEMS = ("Misc items", "Assorted goods", "Mama Ngozi credit", "Sundry", "Customer return - see book")
BAD_NUMBERS = ("see receipt", "??", "TBC", "a few", "N/A")
BAD_DATES = ("31/02/{y}", "00/13/{y}", "32/01/{y}", "29/02/2025")


@dataclass
class Ctx:
    rng: random.Random
    profile: MessProfile
    truth: Truth
    log: RowLog
    root: Path
    header_truth: set = field(default_factory=set)
    unit_truth: set = field(default_factory=set)

    @property
    def items(self) -> dict[str, ItemSpec]:
        return {i.key: i for i in self.truth.spec.items}

    def rel(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def labels(self, fields: list[str]) -> dict[str, str]:
        for _ in range(20):
            labels = {f: self.profile.header(self.rng, f) for f in fields}
            if len(set(v.lower() for v in labels.values())) == len(labels):
                break
        else:
            labels = {
                f: self.profile.headers[f][0] + ("" if i == 0 else f" {i}") for i, f in enumerate(fields)
            }
        self.header_truth.update((v, f) for f, v in labels.items())
        return labels

    def money_cell(self, value: float, *, numeric_ok: bool, ascii_only: bool = False) -> object:
        if numeric_ok and self.rng.random() < 0.4:
            return float(value)
        return self.profile.money(self.rng, value, ascii_only=ascii_only)

    def unit(self, it: ItemSpec, is_pack: bool) -> str:
        unit = it.pack_unit if is_pack else it.base_unit
        word = self.profile.unit_word(self.rng, unit, is_pack)
        self.unit_truth.add((word, unit))
        return word

    def maybe_blank(self, sb: SheetBuilder, rate: float | None = None) -> None:
        if self.rng.random() < (self.profile.blank_row_rate if rate is None else rate):
            sb.add([], "skip", "blank")

    def maybe_broken(
        self,
        sb: SheetBuilder,
        fields: list[str],
        vals: dict,
        d: date,
        reasons: tuple[str, ...] | None = None,
        rate: float | None = None,
    ) -> None:
        if self.rng.random() >= (self.profile.broken_row_rate if rate is None else rate):
            return
        v = dict(vals)
        options = []
        if "qty" in fields:
            options += ["missing_quantity", "unparseable_number"]
        if "date" in fields:
            options.append("invalid_date")
        if "unit" in fields:
            options.append("unknown_unit")
        if "item" in fields:
            options.append("unknown_item")
        if reasons:
            options = [o for o in options if o in reasons]
        if not options:
            return
        reason = self.rng.choice(options)
        if reason == "missing_quantity":
            v["qty"] = ""
        elif reason == "unparseable_number":
            v["qty"] = self.rng.choice(BAD_NUMBERS)
        elif reason == "invalid_date":
            v["date"] = self.rng.choice(BAD_DATES).format(y=d.year)
        elif reason == "unknown_unit":
            v["unit"] = self.rng.choice(("bucket", "mudu", "drum"))
        elif reason == "unknown_item":
            v["item"] = self.rng.choice(UNKNOWN_ITEMS)
        sb.add([v.get(f, "") for f in fields], "broken", reason, written_item=str(v.get("item", "")))


def _by_month(rows: list[dict], key: str) -> dict[tuple[int, int], list[dict]]:
    out: dict[tuple[int, int], list[dict]] = defaultdict(list)
    for r in rows:
        d = r[key]
        out[(d.year, d.month)].append(r)
    return out


# ---------------------------------------------------------------- shop files


def shop_sales_books(c: Ctx) -> None:
    sales = [m for m in c.truth.stock_movement if m["type"] == "sale"]
    by_month = _by_month(sales, "date")
    name = c.truth.spec.name.upper()
    for year, fmt in ((2024, "xls"), (2025, "xlsx")):
        path = c.root / "Sales" / (f"Sales Book {year}.xls" if fmt == "xls" else f"Sales {year}.xlsx")
        fields = ["date", "item", "qty", "unit", "unit_price", "amount"]
        labels = c.labels(fields)
        allow_excel = True
        dominant = c.profile.pick_date_style(c.rng, allow_excel)
        sheets = []
        for month in range(1, 13):
            first = date(year, month, 1)
            sheet_name = first.strftime("%b %Y").upper() if fmt == "xls" else first.strftime("%B")
            sb = SheetBuilder(c.log, c.rel(path), sheet_name, sheet_name)
            sb.add([f"{name} - DAILY SALES"], "skip", "title", merge_to=6)
            if fmt == "xls":
                sb.add([f"Month: {first:%B %Y}"], "skip", "title")
            else:
                sb.add([c.truth.spec.address], "skip", "title")
                sb.add([], "skip", "blank")
            sb.add([labels[f] for f in fields], "skip", "header")
            total = 0.0
            for m in by_month.get((year, month), []):
                it = c.items[m["_item"]]
                pack = m["_rec_pack"]
                per_unit = m["unit_price"] * (it.pack_size if pack else 1)
                amount = per_unit * m["_rec_qty"]
                total += amount
                written = c.profile.messy_name(c.rng, it.name)
                vals = {
                    "date": c.profile.date_value(c.rng, m["date"], dominant, allow_excel),
                    "item": written,
                    "qty": m["_rec_qty"],
                    "unit": c.unit(it, pack),
                    "unit_price": c.money_cell(per_unit, numeric_ok=True),
                    "amount": c.money_cell(amount, numeric_ok=True),
                }
                c.maybe_blank(sb)
                sb.add(
                    [vals[f] for f in fields],
                    "data",
                    table="stock_movement",
                    ids=m["movement_id"],
                    written_item=written,
                )
                c.maybe_broken(sb, fields, vals, m["date"])
            sb.add([], "skip", "blank")
            sb.add(["TOTAL", "", "", "", "", c.money_cell(total, numeric_ok=True)], "skip", "total")
            sheets.append(sb)
        (render_xls if fmt == "xls" else render_xlsx)(path, sheets)
        set_mtime(path, date(year, 12, 31))


def shop_purchases(c: Ctx) -> None:
    path = c.root / "Purchases" / "purchases_2024_2025.csv"
    fields = ["date", "supplier", "item", "qty", "unit", "unit_cost", "total_cost"]
    labels = c.labels(fields)
    sb = SheetBuilder(c.log, c.rel(path), "")
    sb.add([labels[f] for f in fields], "skip", "header")
    sup = {s.key: s.name for s in c.truth.spec.suppliers}
    dominant = c.profile.pick_date_style(c.rng, False)
    ascii_only = c.profile.csv_encoding.lower() != "utf-8"
    for m in (m for m in c.truth.stock_movement if m["type"] == "purchase"):
        it = c.items[m["_item"]]
        per_pack = m["unit_cost"] * it.pack_size
        written = c.profile.messy_name(c.rng, it.name)
        vals = {
            "date": c.profile.date_value(c.rng, m["date"], dominant, False),
            "supplier": sup[m["_supplier"]],
            "item": written,
            "qty": m["_rec_qty"],
            "unit": c.unit(it, True),
            "unit_cost": c.money_cell(per_pack, numeric_ok=False, ascii_only=ascii_only),
            "total_cost": c.money_cell(per_pack * m["_rec_qty"], numeric_ok=False, ascii_only=ascii_only),
        }
        c.maybe_blank(sb)
        sb.add(
            [vals[f] for f in fields],
            "data",
            table="stock_movement",
            ids=m["movement_id"],
            written_item=written,
        )
        c.maybe_broken(sb, fields, vals, m["date"])
    render_delimited(path, sb, c.profile.csv_delimiter, c.profile.csv_encoding)
    set_mtime(path, date(2025, 12, 31))


def shop_store_book(c: Ctx) -> None:
    path = c.root / "Store Book.xlsx"
    rel = c.rel(path)
    names = {"store": ("Store room", "Store", "STORE"), "floor": ("Shop floor", "Shop", "Floor")}

    t_fields = ["date", "item", "qty", "unit", "from_location", "to_location"]
    t_labels = c.labels(t_fields)
    tsb = SheetBuilder(c.log, rel, "Transfers", "Transfers")
    tsb.add([t_labels[f] for f in t_fields], "skip", "header")
    dominant = c.profile.pick_date_style(c.rng, True)
    moves = c.truth.stock_movement
    outs = [m for m in moves if m["type"] == "transfer" and m["_leg"] == "out"]
    ins = {m["_ref"]: m for m in moves if m["type"] == "transfer" and m["_leg"] == "in"}
    for m in outs:
        it = c.items[m["_item"]]
        partner = ins[m["_ref"]]
        written = c.profile.messy_name(c.rng, it.name)
        vals = {
            "date": c.profile.date_value(c.rng, m["date"], dominant, True),
            "item": written,
            "qty": m["_rec_qty"],
            "unit": c.unit(it, m["_rec_pack"]),
            "from_location": c.rng.choice(names[m["_loc"]]),
            "to_location": c.rng.choice(names[partner["_loc"]]),
        }
        c.maybe_blank(tsb)
        tsb.add(
            [vals[f] for f in t_fields],
            "data",
            table="stock_movement",
            ids=f"{m['movement_id']}|{partner['movement_id']}",
            written_item=written,
        )
        c.maybe_broken(tsb, t_fields, vals, m["date"])

    d_fields = ["date", "item", "qty", "unit", "reason"]
    d_labels = c.labels(d_fields)
    dsb = SheetBuilder(c.log, rel, "Damages", "Damages")
    dsb.add([d_labels[f] for f in d_fields], "skip", "header")
    for m in (m for m in moves if m["type"] == "adjustment"):
        it = c.items[m["_item"]]
        written = c.profile.messy_name(c.rng, it.name)
        vals = {
            "date": c.profile.date_value(c.rng, m["date"], dominant, True),
            "item": written,
            "qty": m["_rec_qty"],
            "unit": c.unit(it, False),
            "reason": m["_reason"],
        }
        dsb.add(
            [vals[f] for f in d_fields],
            "data",
            table="stock_movement",
            ids=m["movement_id"],
            written_item=written,
        )
    render_xlsx(path, [tsb, dsb])
    set_mtime(path, date(2025, 12, 31))


def shop_stock_counts(c: Ctx) -> None:
    by_date: dict[date, list[dict]] = defaultdict(list)
    for s in c.truth.stock_count:
        by_date[s["count_date"]].append(s)
    loc_names = {"store": ("Store room", "Store"), "floor": ("Shop floor", "Shop")}
    for d, counts in sorted(by_date.items()):
        path = c.root / "Stock Count" / f"Stock Count - {d:%b %Y}.docx"
        fields = ["serial", "item", "location", "qty", "unit"]
        labels = c.labels(fields)
        sb = SheetBuilder(c.log, c.rel(path), "table1")
        sb.add([labels[f] for f in fields], "skip", "header")
        for n, s in enumerate(sorted(counts, key=lambda x: (x["_loc"], x["count_id"])), 1):
            it = c.items[s["_item"]]
            q = s["qty_base_unit"]
            if q == 0:
                qty, pack = c.rng.choice(c.profile.zero_words), False
            elif q % it.pack_size == 0 and s["_loc"] == "store" and c.rng.random() < 0.7:
                qty, pack = q // it.pack_size, True
            else:
                qty, pack = q, False
            written = c.profile.messy_name(c.rng, it.name)
            sb.add(
                [n, written, c.rng.choice(loc_names[s["_loc"]]), qty, c.unit(it, pack)],
                "data",
                table="stock_count",
                ids=s["count_id"],
                written_item=written,
            )
        render_docx(path, [c.truth.spec.name.upper(), f"Stock count as at {d:%d %B %Y}"], sb)
        set_mtime(path, d)


def price_list_xlsx(c: Ctx) -> None:
    path = c.root / "Price List.xlsx"
    fields = ["item", "cost_price", "selling_price", "effective_date"]
    labels = c.labels(fields)
    sb = SheetBuilder(c.log, c.rel(path), "Prices", "Prices")
    sb.add(["PRICE LIST HISTORY"], "skip", "title", merge_to=4)
    sb.add([labels[f] for f in fields], "skip", "header")
    dominant = c.profile.pick_date_style(c.rng, True)
    for p in sorted(c.truth.price_history, key=lambda x: (x["effective_date"], x["price_id"])):
        it = c.items[p["_item"]]
        written = c.profile.messy_name(c.rng, it.name)
        sb.add(
            [
                written,
                c.money_cell(p["cost_price"], numeric_ok=True),
                c.money_cell(p["selling_price"], numeric_ok=True),
                c.profile.date_value(c.rng, p["effective_date"], dominant, True),
            ],
            "data",
            table="price_history",
            ids=p["price_id"],
            written_item=written,
        )
    render_xlsx(path, [sb])
    set_mtime(path, date(2025, 12, 31))


# ------------------------------------------------------------ pharmacy files


def pharmacy_pos_exports(c: Ctx) -> None:
    codes = {it.key: f"PH{i:04d}" for i, it in enumerate(c.truth.spec.items, 1)}
    batches = {b["batch_id"]: b for b in c.truth.batch}
    sales = [m for m in c.truth.stock_movement if m["type"] == "sale"]
    c.header_truth.update(
        {
            ("TxnDateTime", "date"),
            ("ProductCode", "product_code"),
            ("Description", "item"),
            ("BatchNo", "batch"),
            ("Qty", "qty"),
            ("UnitPrice", "unit_price"),
            ("LineTotal", "amount"),
        }
    )
    for (year, month), rows in sorted(_by_month(sales, "date").items()):
        path = c.root / "POS Exports" / f"sales_{year}-{month:02d}.txt"
        sb = SheetBuilder(c.log, c.rel(path), "")
        first = date(year, month, 1)
        sb.add([c.truth.spec.name.upper()], "skip", "title")
        sb.add([f"Sales export {first:%d/%m/%Y} - {month_end(first):%d/%m/%Y}"], "skip", "title")
        sb.add([], "skip", "blank")
        sb.add(
            ["TxnDateTime", "ProductCode", "Description", "BatchNo", "Qty", "UnitPrice", "LineTotal"],
            "skip",
            "header",
        )
        n = 0
        for m in sorted(rows, key=lambda x: (x["_stamp"], x["movement_id"])):
            it = c.items[m["_item"]]
            desc = it.name.upper()[:24]
            qty = -m["qty_base_unit"]
            sb.add(
                [
                    m["_stamp"].strftime("%Y-%m-%d %H:%M"),
                    codes[it.key],
                    desc,
                    batches[m["batch_id"]]["batch_no"],
                    qty,
                    f"{m['unit_price']:.2f}",
                    f"{m['unit_price'] * qty:.2f}",
                ],
                "data",
                table="stock_movement",
                ids=m["movement_id"],
                written_item=desc,
            )
            n += 1
            if c.rng.random() < c.profile.broken_row_rate / 2:
                stamp = m["_stamp"].strftime("%Y-%m-%d %H:%M")
                sb.add(
                    [stamp, "PH9999", "MISC SALE", "", 1, "500.00", "500.00"],
                    "broken",
                    "unknown_item",
                    written_item="MISC SALE",
                )
                n += 1
        sb.add([], "skip", "blank")
        sb.add([f"Total lines: {n}"], "skip", "footer")
        render_delimited(path, sb, "\t", "utf-8-sig")
        set_mtime(path, month_end(first))


EXPIRY_STYLES = ("%m/%Y", "%b-%Y", "%Y-%m-%d", "%d/%m/%Y")


def _expiry(c: Ctx, d: date) -> str:
    return d.strftime(c.rng.choice(EXPIRY_STYLES))


def pharmacy_grn_pdfs(c: Ctx) -> None:
    batches = {b["batch_id"]: b for b in c.truth.batch}
    sup = {s.key: s.name for s in c.truth.spec.suppliers}
    purchases = [m for m in c.truth.stock_movement if m["type"] == "purchase"]
    per_page = 26
    for year in (2024, 2025):
        path = c.root / "Goods Received" / f"GRN Report {year}.pdf"
        rel = c.rel(path)
        fields = ["date", "supplier", "item", "batch", "expiry", "qty", "unit", "unit_cost"]
        labels = c.labels(fields)
        dominant = c.profile.pick_date_style(c.rng, False)
        rows: list[tuple[list, str, str, str, str]] = []
        for m in (m for m in purchases if m["date"].year == year):
            it = c.items[m["_item"]]
            b = batches[m["batch_id"]]
            written = c.profile.messy_name(c.rng, it.name)
            vals = {
                "date": c.profile.date_value(c.rng, m["date"], dominant, False),
                "supplier": sup[m["_supplier"]],
                "item": written,
                "batch": b["batch_no"],
                "expiry": _expiry(c, b["expiry_date"]),
                "qty": m["_rec_qty"],
                "unit": c.unit(it, True),
                "unit_cost": c.profile.money(c.rng, m["unit_cost"] * it.pack_size, ascii_only=True),
            }
            rows.append(([vals[f] for f in fields], "data", "", m["movement_id"], written))
            if c.rng.random() < c.profile.broken_row_rate:
                reason = c.rng.choice(("missing_quantity", "unknown_item", "invalid_date"))
                bad = dict(vals)
                if reason == "missing_quantity":
                    bad["qty"] = ""
                elif reason == "unknown_item":
                    bad["item"] = c.rng.choice(UNKNOWN_ITEMS)
                else:
                    bad["date"] = c.rng.choice(BAD_DATES).format(y=year)
                rows.append(([bad[f] for f in fields], "broken", reason, "", str(bad["item"])))
        pages = []
        for p in range(0, len(rows), per_page):
            sb = SheetBuilder(c.log, rel, f"page{p // per_page + 1}")
            sb.add([labels[f] for f in fields], "skip", "header")
            for cells, kind, reason, ids, written in rows[p : p + per_page]:
                if kind == "data":
                    sb.add(cells, "data", table="stock_movement", ids=ids, written_item=written)
                else:
                    sb.add(cells, "broken", reason, written_item=written)
            pages.append(sb)
        render_pdf(
            path,
            [
                c.truth.spec.name.upper(),
                f"Goods Received Notes - {year}",
                "Report generated by StockKeeper Pro",
            ],
            pages,
            (22, 52, 62, 24, 24, 14, 16, 28),
        )
        set_mtime(path, date(year, 12, 31))


def pharmacy_stock_takes(c: Ctx) -> None:
    batches = {b["batch_id"]: b for b in c.truth.batch}
    by_date: dict[date, list[dict]] = defaultdict(list)
    for s in c.truth.stock_count:
        by_date[s["count_date"]].append(s)
    for d, counts in sorted(by_date.items()):
        label = f"Q{(d.month - 1) // 3 + 1} {d.year}" if d.year >= 2024 else f"{d:%b %Y}"
        path = c.root / "Stock Taking" / f"Stock Take {label}.xlsx"
        fields = ["item", "batch", "expiry", "qty"]
        labels = c.labels(fields)
        sb = SheetBuilder(c.log, c.rel(path), "Stock Take", "Stock Take")
        sb.add([f"STOCK TAKE - {d:%d/%m/%Y}"], "skip", "title", merge_to=4)
        sb.add([labels[f] for f in fields], "skip", "header")
        for s in sorted(counts, key=lambda x: (x["_item"], x["batch_id"])):
            it = c.items[s["_item"]]
            b = batches[s["batch_id"]]
            written = c.profile.messy_name(c.rng, it.name)
            c.maybe_blank(sb)
            sb.add(
                [written, b["batch_no"], _expiry(c, b["expiry_date"]), s["qty_base_unit"]],
                "data",
                table="stock_count",
                ids=s["count_id"],
                written_item=written,
            )
        render_xlsx(path, [sb])
        set_mtime(path, d)


def pharmacy_waste_log(c: Ctx) -> None:
    path = c.root / "Expired and Damaged Log.docx"
    batches = {b["batch_id"]: b for b in c.truth.batch}
    fields = ["date", "item", "batch", "qty", "reason"]
    labels = c.labels(fields)
    sb = SheetBuilder(c.log, c.rel(path), "table1")
    sb.add([labels[f] for f in fields], "skip", "header")
    dominant = c.profile.pick_date_style(c.rng, False)
    for m in (m for m in c.truth.stock_movement if m["type"] in ("waste", "adjustment")):
        it = c.items[m["_item"]]
        written = c.profile.messy_name(c.rng, it.name)
        vals = {
            "date": c.profile.date_value(c.rng, m["date"], dominant, False),
            "item": written,
            "batch": batches[m["batch_id"]]["batch_no"],
            "qty": m["_rec_qty"],
            "reason": m["_reason"],
        }
        sb.add(
            [vals[f] for f in fields],
            "data",
            table="stock_movement",
            ids=m["movement_id"],
            written_item=written,
        )
        c.maybe_broken(sb, fields, vals, m["date"], reasons=("missing_quantity", "invalid_date"))
    render_docx(path, [c.truth.spec.name.upper(), "Expired and Damaged Items Log"], sb)
    set_mtime(path, date(2025, 12, 31))


def pharmacy_price_changes(c: Ctx) -> None:
    path = c.root / "price_changes.csv"
    fields = ["effective_date", "item", "cost_price", "selling_price"]
    labels = c.labels(fields)
    sb = SheetBuilder(c.log, c.rel(path), "")
    sb.add([labels[f] for f in fields], "skip", "header")
    dominant = c.profile.pick_date_style(c.rng, False)
    for p in sorted(c.truth.price_history, key=lambda x: (x["effective_date"], x["price_id"])):
        it = c.items[p["_item"]]
        written = c.profile.messy_name(c.rng, it.name)
        sb.add(
            [
                c.profile.date_value(c.rng, p["effective_date"], dominant, False),
                written,
                c.profile.money(c.rng, p["cost_price"], ascii_only=True),
                c.profile.money(c.rng, p["selling_price"], ascii_only=True),
            ],
            "data",
            table="price_history",
            ids=p["price_id"],
            written_item=written,
        )
    render_delimited(path, sb, ",", "utf-8")
    set_mtime(path, date(2025, 12, 31))


WRITERS = {
    "shop": (shop_sales_books, shop_purchases, shop_store_book, shop_stock_counts, price_list_xlsx),
    "pharmacy": (
        pharmacy_pos_exports,
        pharmacy_grn_pdfs,
        pharmacy_stock_takes,
        pharmacy_waste_log,
        pharmacy_price_changes,
    ),
}
