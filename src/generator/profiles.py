"""Mess profiles: how badly a business keeps its records.

The engine is developed against `dev`. The held-out benchmark profiles (header names, date and
money formats, unit spellings and name habits the engine never saw while it was built) are kept
private so the published scores stay honest; they are available on request.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass
from datetime import date, datetime


@dataclass(frozen=True)
class MessProfile:
    name: str
    headers: dict[str, tuple[str, ...]]
    date_styles: tuple[str, ...]
    money_styles: tuple[str, ...]
    base_unit_words: dict[str, tuple[str, ...]]
    pack_unit_words: dict[str, tuple[str, ...]]
    zero_words: tuple[str, ...]
    typo_rate: float
    typo_styles: tuple[str, ...]
    blank_row_rate: float
    broken_row_rate: float
    csv_delimiter: str
    csv_encoding: str

    def header(self, rng: random.Random, field: str) -> str:
        return rng.choice(self.headers[field])

    def pick_date_style(self, rng: random.Random, allow_excel: bool) -> str:
        styles = [s for s in self.date_styles if allow_excel or s != "excel"]
        return rng.choice(styles)

    def date_value(self, rng: random.Random, d: date, dominant: str, allow_excel: bool) -> object:
        style = dominant
        if rng.random() < 0.12:
            style = self.pick_date_style(rng, allow_excel)
        if style == "excel":
            return datetime(d.year, d.month, d.day)
        return d.strftime(style)

    def money(self, rng: random.Random, value: float, ascii_only: bool = False) -> str:
        styles = [s for s in self.money_styles if not ascii_only or s.isascii()]
        return rng.choice(styles).format(value)

    def unit_word(self, rng: random.Random, unit: str, is_pack: bool) -> str:
        table = self.pack_unit_words if is_pack else self.base_unit_words
        return rng.choice(table.get(unit, (unit,)))

    def messy_name(self, rng: random.Random, name: str) -> str:
        if rng.random() >= self.typo_rate:
            return name
        return _apply_typo(rng, name, rng.choice(self.typo_styles))


_SIZE = re.compile(r"(\d+(?:\.\d+)?)\s?(g|kg|ml|l|cl|mg|cm)\b", re.IGNORECASE)
_ABBREV = {
    "Milk": "Mlk",
    "Powder": "Pdr",
    "Tablets": "Tab",
    "Capsules": "Cap",
    "Detergent": "Det",
    "Vegetable": "Veg",
    "Chicken": "Chkn",
    "Spaghetti": "Spag",
    "Sardine": "Sard",
    "Syrup": "Syr",
}


def _swap_letters(rng: random.Random, name: str) -> str:
    words = name.split()
    candidates = [i for i, w in enumerate(words) if w.isalpha() and len(w) > 3]
    if not candidates:
        return name
    i = rng.choice(candidates)
    w = words[i]
    j = rng.randrange(1, len(w) - 2)
    words[i] = w[:j] + w[j + 1] + w[j] + w[j + 2 :]
    return " ".join(words)


def _double_letter(rng: random.Random, name: str) -> str:
    words = name.split()
    candidates = [i for i, w in enumerate(words) if w.isalpha() and len(w) > 3]
    if not candidates:
        return name
    i = rng.choice(candidates)
    w = words[i]
    j = rng.randrange(1, len(w) - 1)
    words[i] = w[:j] + w[j] + w[j:]
    return " ".join(words)


def _drop_vowel(rng: random.Random, name: str) -> str:
    words = name.split()
    candidates = [i for i, w in enumerate(words) if w.isalpha() and len(w) > 4]
    if not candidates:
        return name
    i = rng.choice(candidates)
    w = words[i]
    vowels = [j for j, c in enumerate(w) if c.lower() in "aeiou" and j > 0]
    if not vowels:
        return name
    j = rng.choice(vowels)
    words[i] = w[:j] + w[j + 1 :]
    return " ".join(words)


def _apply_typo(rng: random.Random, name: str, style: str) -> str:
    if style == "lower":
        return name.lower()
    if style == "upper":
        return name.upper()
    if style == "size_space":
        if _SIZE.search(name):
            if re.search(r"\d\s(g|kg|ml|l|cl|mg|cm)\b", name, re.IGNORECASE):
                return _SIZE.sub(lambda m: f"{m.group(1)}{m.group(2)}", name)
            return _SIZE.sub(lambda m: f"{m.group(1)} {m.group(2)}", name)
        return name.lower()
    if style == "swap":
        return _swap_letters(rng, name)
    if style == "double":
        return _double_letter(rng, name)
    if style == "drop_vowel":
        return _drop_vowel(rng, name)
    if style == "abbrev":
        return " ".join(_ABBREV.get(w, w) for w in name.split())
    if style == "no_space":
        m = _SIZE.search(name)
        words = (name[: m.start()] if m else name).split()
        return "".join(words[:2]) + " " + " ".join(words[2:]) + (" " + m.group(0) if m else "")
    if style == "drop_last":
        words = name.split()
        i = rng.randrange(len(words))
        if len(words[i]) > 4 and words[i].isalpha():
            words[i] = words[i][:-1]
        return " ".join(words)
    if style == "dup_space":
        return name.replace(" ", "  ", 1)
    if style == "brand_upper":
        first, _, rest = name.partition(" ")
        return f"{first.upper()} {rest}".strip()
    if style == "hyphen":
        return "-".join(name.split(" ", 1)) if " " in name else name
    if style == "size_words":
        spoken = {"g": "grams", "kg": "kilo", "ml": "mls", "l": "litre", "cl": "cl", "mg": "mg", "cm": "cm"}
        return _SIZE.sub(lambda m: f"{m.group(1)} {spoken[m.group(2).lower()]}", name)
    if style == "plural_drop":
        words = name.split()
        return " ".join(w[:-1] if w.endswith("s") and len(w) > 4 else w for w in words)
    if style == "reorder":
        m = _SIZE.search(name)
        if m:
            rest = (name[: m.start()] + name[m.end() :]).strip()
            return f"{m.group(0)} {rest}"
        return name
    raise ValueError(style)


DEV = MessProfile(
    name="dev",
    headers={
        "date": ("Date", "DATE", "Txn Date", "Trans Date"),
        "item": ("Item", "Product", "Description", "Product Description", "ITEM NAME"),
        "qty": ("Qty", "Quantity", "QTY"),
        "unit": ("Unit", "UOM", "Units"),
        "unit_price": ("Price", "Unit Price", "Rate", "Selling Price"),
        "amount": ("Amount", "Total", "Amt"),
        "supplier": ("Supplier", "Vendor", "Supplied By"),
        "unit_cost": ("Cost", "Unit Cost", "Cost Price"),
        "total_cost": ("Total", "Total Cost", "Amount"),
        "location": ("Location", "Where", "Store"),
        "from_location": ("From", "From Location"),
        "to_location": ("To", "To Location"),
        "reason": ("Reason", "Remark", "Remarks"),
        "batch": ("Batch", "Batch No", "Batch Number", "Lot No"),
        "expiry": ("Expiry", "Exp Date", "Expiry Date"),
        "cost_price": ("Cost Price", "Cost", "CP"),
        "selling_price": ("Selling Price", "Price", "SP"),
        "effective_date": ("Effective From", "Effective Date", "From Date"),
        "serial": ("S/N", "SN", "No"),
    },
    date_styles=("%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "excel"),
    money_styles=("{:,.0f}", "N{:,.0f}", "{:,.2f}", "₦{:,.0f}", "{:.0f}"),
    base_unit_words={
        "piece": ("pcs", "pc", "piece"),
        "tin": ("tin", "tins", "pcs"),
        "bottle": ("btl", "bottle", "bottles"),
        "pack": ("pack", "pkt", "packs"),
        "sachet": ("sachet", "sachets"),
        "roll": ("roll", "rolls"),
    },
    pack_unit_words={
        "carton": ("ctn", "carton", "ctns", "CTN"),
        "bale": ("bale", "bales"),
        "pack": ("pack", "pk"),
        "box": ("box", "boxes", "BOX"),
    },
    zero_words=("0", "-", "nil"),
    typo_rate=0.18,
    typo_styles=("lower", "upper", "size_space", "swap", "double"),
    blank_row_rate=0.02,
    broken_row_rate=0.01,
    csv_delimiter=";",
    csv_encoding="cp1252",
)

PROFILES = {"dev": DEV}
