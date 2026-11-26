"""Simulate the true clean history of a business: the answer key.

Movements carry signed qty_base_unit (+ in, - out). Fields starting with "_" are
recording hints for the file writers and are not part of the answer key.
"""

from __future__ import annotations

import calendar
import math
import random
import string
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from generator.catalog import BusinessSpec, ItemSpec

START = date(2024, 1, 1)
END = date(2025, 12, 31)


@dataclass
class Truth:
    business_id: str
    spec: BusinessSpec
    business: list[dict] = field(default_factory=list)
    location: list[dict] = field(default_factory=list)
    item: list[dict] = field(default_factory=list)
    item_variant: list[dict] = field(default_factory=list)
    unit_conversion: list[dict] = field(default_factory=list)
    batch: list[dict] = field(default_factory=list)
    supplier: list[dict] = field(default_factory=list)
    stock_movement: list[dict] = field(default_factory=list)
    stock_count: list[dict] = field(default_factory=list)
    price_history: list[dict] = field(default_factory=list)

    TABLES = (
        "business",
        "location",
        "item",
        "item_variant",
        "unit_conversion",
        "batch",
        "supplier",
        "stock_movement",
        "stock_count",
        "price_history",
    )


def poisson(rng: random.Random, lam: float) -> int:
    if lam <= 0:
        return 0
    limit = math.exp(-lam)
    k, p = 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


def month_end(d: date) -> date:
    return date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])


def _round_price(v: float) -> float:
    step = 50 if v >= 1000 else 10
    return float(round(v / step) * step)


def normalise_name(name: str) -> str:
    return " ".join(name.lower().replace("/", " / ").split())


class Sim:
    def __init__(self, business_id: str, spec: BusinessSpec, rng: random.Random):
        self.rng = rng
        self.t = Truth(business_id, spec)
        self.prefix = {"shop": "SHP", "pharmacy": "PHM"}[spec.kind]
        self.n_move = 0
        self.n_count = 0
        self.n_price = 0
        self.n_batch = 0
        self.items = {i.key: i for i in spec.items}
        self.item_id: dict[str, str] = {}
        self.variant_id: dict[str, str] = {}
        self.loc_id: dict[str, str] = {}
        self.sup_id: dict[str, str] = {}
        self.prices: dict[str, tuple[float, float]] = {}
        self.next_change: dict[str, date] = {}
        self._master_data()

    def _master_data(self) -> None:
        s, t, p = self.t.spec, self.t, self.prefix
        t.business.append({"business_id": t.business_id, "name": s.name, "type": s.kind, "currency": "NGN"})
        for i, (key, name) in enumerate(s.locations, 1):
            self.loc_id[key] = f"{p}-L{i}"
            t.location.append({"location_id": self.loc_id[key], "business_id": t.business_id, "name": name})
        for i, sup in enumerate(s.suppliers, 1):
            self.sup_id[sup.key] = f"{p}-S{i}"
            t.supplier.append(
                {
                    "supplier_id": self.sup_id[sup.key],
                    "business_id": t.business_id,
                    "name": sup.name,
                    "phone": sup.phone,
                }
            )
        for i, it in enumerate(s.items, 1):
            self.item_id[it.key] = f"{p}-I{i:03d}"
            self.variant_id[it.key] = f"{p}-V{i:03d}"
            t.item.append(
                {
                    "item_id": self.item_id[it.key],
                    "business_id": t.business_id,
                    "name": it.name,
                    "normalised_name": normalise_name(it.name),
                    "category": it.category,
                    "base_unit": it.base_unit,
                }
            )
            t.item_variant.append(
                {
                    "variant_id": self.variant_id[it.key],
                    "item_id": self.item_id[it.key],
                    "attributes": "",
                    "barcode": "",
                }
            )
            t.unit_conversion.append(
                {
                    "item_id": self.item_id[it.key],
                    "from_unit": it.pack_unit,
                    "to_unit": it.base_unit,
                    "factor": it.pack_size,
                }
            )
            self._set_price(it, START, it.cost, it.price)

    def _set_price(self, it: ItemSpec, d: date, cost: float, price: float) -> None:
        self.prices[it.key] = (cost, price)
        self.n_price += 1
        self.t.price_history.append(
            {
                "price_id": f"{self.prefix}-P{self.n_price:05d}",
                "variant_id": self.variant_id[it.key],
                "effective_date": d,
                "cost_price": cost,
                "selling_price": price,
                "_item": it.key,
            }
        )
        self.next_change[it.key] = d + timedelta(days=self.rng.randint(75, 150))

    def update_prices(self, d: date) -> None:
        for it in self.t.spec.items:
            if d >= self.next_change[it.key]:
                cost, price = self.prices[it.key]
                k = 1 + self.rng.uniform(0.04, 0.15)
                new_price = _round_price(price * k)
                new_cost = _round_price(new_price * cost / price)
                self._set_price(it, d, new_cost, new_price)

    def move(
        self,
        d: date,
        it: ItemSpec,
        loc: str,
        mtype: str,
        qty: int,
        *,
        batch_id: str = "",
        unit_cost: float | None = None,
        unit_price: float | None = None,
        **rec,
    ) -> dict:
        self.n_move += 1
        m = {
            "movement_id": f"{self.prefix}-M{self.n_move:06d}",
            "variant_id": self.variant_id[it.key],
            "batch_id": batch_id,
            "location_id": self.loc_id[loc],
            "date": d,
            "type": mtype,
            "qty_base_unit": qty,
            "unit_cost": unit_cost,
            "unit_price": unit_price,
            "_item": it.key,
            "_loc": loc,
        }
        m.update({f"_{k}": v for k, v in rec.items()})
        self.t.stock_movement.append(m)
        return m

    def count(self, d: date, it: ItemSpec, loc: str, qty: int, batch_id: str = "") -> None:
        self.n_count += 1
        self.t.stock_count.append(
            {
                "count_id": f"{self.prefix}-C{self.n_count:06d}",
                "variant_id": self.variant_id[it.key],
                "batch_id": batch_id,
                "location_id": self.loc_id[loc],
                "count_date": d,
                "qty_base_unit": qty,
                "_item": it.key,
                "_loc": loc,
            }
        )

    def new_batch(self, it: ItemSpec, received: date) -> dict:
        self.n_batch += 1
        lo, hi = it.shelf_life_days or (365, 730)
        expiry = month_end(received + timedelta(days=self.rng.randint(lo, hi)))
        letters = "".join(self.rng.choices(string.ascii_uppercase, k=2))
        b = {
            "batch_id": f"{self.prefix}-B{self.n_batch:05d}",
            "variant_id": self.variant_id[it.key],
            "batch_no": f"{letters}{self.rng.randint(1000, 99999)}",
            "expiry_date": expiry,
            "_item": it.key,
        }
        self.t.batch.append(b)
        return b


def _days():
    d = START
    while d <= END:
        yield d
        d += timedelta(days=1)


def simulate_shop(business_id: str, spec: BusinessSpec, rng: random.Random) -> Truth:
    sim = Sim(business_id, spec, rng)
    stock = {(it.key, loc): 0 for it in spec.items for loc in ("floor", "store")}
    opening = START - timedelta(days=1)
    for it in spec.items:
        stock[(it.key, "floor")] = max(2, round(it.daily_rate * 5))
        stock[(it.key, "store")] = it.pack_size * rng.randint(1, 3)
        for loc in ("floor", "store"):
            sim.count(opening, it, loc, stock[(it.key, loc)])

    for d in _days():
        trading = d.weekday() != 6
        if trading:
            sim.update_prices(d)
            for it in spec.items:
                cost, _ = sim.prices[it.key]
                total = stock[(it.key, "floor")] + stock[(it.key, "store")]
                if total <= it.daily_rate * 7 + 2:
                    cartons = max(1, math.ceil(it.daily_rate * 21 / it.pack_size))
                    qty = cartons * it.pack_size
                    stock[(it.key, "store")] += qty
                    sim.move(
                        d,
                        it,
                        "store",
                        "purchase",
                        qty,
                        unit_cost=cost,
                        rec_qty=cartons,
                        rec_pack=True,
                        supplier=it.supplier,
                    )
            for it in spec.items:
                floor, store = stock[(it.key, "floor")], stock[(it.key, "store")]
                if floor < max(it.daily_rate * 3, 2) and store > 0:
                    want = max(1, math.ceil(it.daily_rate * 7 / it.pack_size)) * it.pack_size
                    if store >= it.pack_size:
                        qty = min(want, (store // it.pack_size) * it.pack_size)
                        rec_qty, rec_pack = qty // it.pack_size, True
                    else:
                        qty, rec_qty, rec_pack = store, store, False
                    stock[(it.key, "store")] -= qty
                    stock[(it.key, "floor")] += qty
                    ref = f"T{sim.n_move + 1}"
                    sim.move(
                        d,
                        it,
                        "store",
                        "transfer",
                        -qty,
                        rec_qty=rec_qty,
                        rec_pack=rec_pack,
                        ref=ref,
                        leg="out",
                    )
                    sim.move(
                        d, it, "floor", "transfer", qty, rec_qty=rec_qty, rec_pack=rec_pack, ref=ref, leg="in"
                    )
            weekday_factor = 1.4 if d.weekday() == 5 else 1.0
            for it in spec.items:
                _, price = sim.prices[it.key]
                sold = min(poisson(rng, it.daily_rate * weekday_factor), stock[(it.key, "floor")])
                if sold <= 0:
                    continue
                stock[(it.key, "floor")] -= sold
                if sold >= it.pack_size and rng.random() < 0.5:
                    cartons = sold // it.pack_size
                    rest = sold - cartons * it.pack_size
                    sim.move(
                        d,
                        it,
                        "floor",
                        "sale",
                        -cartons * it.pack_size,
                        unit_price=price,
                        rec_qty=cartons,
                        rec_pack=True,
                    )
                    if rest:
                        sim.move(
                            d, it, "floor", "sale", -rest, unit_price=price, rec_qty=rest, rec_pack=False
                        )
                else:
                    sim.move(d, it, "floor", "sale", -sold, unit_price=price, rec_qty=sold, rec_pack=False)
            if rng.random() < 0.05:
                it = rng.choice(spec.items)
                q = min(rng.randint(1, 3), stock[(it.key, "floor")])
                if q > 0:
                    stock[(it.key, "floor")] -= q
                    sim.move(
                        d,
                        it,
                        "floor",
                        "adjustment",
                        -q,
                        rec_qty=q,
                        rec_pack=False,
                        reason=rng.choice(["Damaged", "Rat damage", "Broken", "Spoilt"]),
                    )
            if rng.random() < 0.03:
                it = rng.choice(spec.items)
                if stock[(it.key, "floor")] > 0:
                    stock[(it.key, "floor")] -= 1
        if d == month_end(d):
            for it in spec.items:
                for loc in ("floor", "store"):
                    sim.count(d, it, loc, stock[(it.key, loc)])
    return sim.t


def simulate_pharmacy(business_id: str, spec: BusinessSpec, rng: random.Random) -> Truth:
    sim = Sim(business_id, spec, rng)
    live: dict[str, list[dict]] = {it.key: [] for it in spec.items}
    qty_of: dict[str, int] = {}
    opening = START - timedelta(days=1)
    for it in spec.items:
        for _ in range(rng.randint(1, 2)):
            b = sim.new_batch(it, opening - timedelta(days=rng.randint(30, 200)))
            if b["expiry_date"] <= opening + timedelta(days=30):
                b["expiry_date"] = month_end(opening + timedelta(days=rng.randint(60, 400)))
            qty_of[b["batch_id"]] = max(3, round(it.daily_rate * rng.randint(8, 20)))
            live[it.key].append(b)
            sim.count(opening, it, "dispensary", qty_of[b["batch_id"]], b["batch_id"])

    for d in _days():
        for it in spec.items:
            for b in list(live[it.key]):
                if b["expiry_date"] < d:
                    q = qty_of[b["batch_id"]]
                    if q > 0:
                        sim.move(
                            d,
                            it,
                            "dispensary",
                            "waste",
                            -q,
                            batch_id=b["batch_id"],
                            rec_qty=q,
                            rec_pack=False,
                            reason="Expired",
                        )
                        qty_of[b["batch_id"]] = 0
                    live[it.key].remove(b)
        if d.weekday() != 6:
            sim.update_prices(d)
            for it in spec.items:
                cost, _ = sim.prices[it.key]
                on_hand = sum(qty_of[b["batch_id"]] for b in live[it.key])
                if on_hand <= it.daily_rate * 10 + 2:
                    boxes = max(1, math.ceil(it.daily_rate * 30 / it.pack_size))
                    b = sim.new_batch(it, d)
                    qty_of[b["batch_id"]] = boxes * it.pack_size
                    live[it.key].append(b)
                    sim.move(
                        d,
                        it,
                        "dispensary",
                        "purchase",
                        boxes * it.pack_size,
                        batch_id=b["batch_id"],
                        unit_cost=cost,
                        rec_qty=boxes,
                        rec_pack=True,
                        supplier=it.supplier,
                    )
            for it in spec.items:
                _, price = sim.prices[it.key]
                demand = poisson(rng, it.daily_rate)
                for b in sorted(live[it.key], key=lambda x: (x["expiry_date"], x["batch_id"])):
                    if demand <= 0:
                        break
                    q = min(demand, qty_of[b["batch_id"]])
                    if q <= 0:
                        continue
                    qty_of[b["batch_id"]] -= q
                    demand -= q
                    stamp = datetime.combine(d, time(rng.randint(8, 19), rng.randint(0, 59)))
                    sim.move(
                        d,
                        it,
                        "dispensary",
                        "sale",
                        -q,
                        batch_id=b["batch_id"],
                        unit_price=price,
                        rec_qty=q,
                        rec_pack=False,
                        stamp=stamp,
                    )
            if rng.random() < 0.03:
                it = rng.choice(spec.items)
                stocked = [b for b in live[it.key] if qty_of[b["batch_id"]] > 0]
                if stocked:
                    b = rng.choice(stocked)
                    q = min(rng.randint(1, 2), qty_of[b["batch_id"]])
                    qty_of[b["batch_id"]] -= q
                    sim.move(
                        d,
                        it,
                        "dispensary",
                        "adjustment",
                        -q,
                        batch_id=b["batch_id"],
                        rec_qty=q,
                        rec_pack=False,
                        reason=rng.choice(["Damaged", "Broken bottle", "Packaging torn"]),
                    )
        if d == month_end(d) and d.month in (3, 6, 9, 12):
            for it in spec.items:
                for b in sorted(live[it.key], key=lambda x: x["batch_id"]):
                    if qty_of[b["batch_id"]] > 0:
                        sim.count(d, it, "dispensary", qty_of[b["batch_id"]], b["batch_id"])
    return sim.t


SIMULATORS = {"shop": simulate_shop, "pharmacy": simulate_pharmacy}
