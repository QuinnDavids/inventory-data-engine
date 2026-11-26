"""Turn text cells into numbers, naira amounts and dates. Domain-agnostic, and never guesses.

A value that cannot be read comes back empty with an issue, never as zero or a made-up date.

Dates: the hard part is day/month order. "05/02/2024" is 5 February or 2 May. The order is decided
per column from evidence, not assumed:
  dmy_only   values only valid day-first (first number above 12)
  mdy_only   values only valid month-first
  ambiguous  valid both ways with different dates
  fixed      one reading only for another reason (ISO yyyy-mm-dd, month names, 07/07)
Confidence in an order = 1 - 0.5^proof (3 proofs give 0.875). Proof both ways means a mixed column:
low confidence, a person decides. A column with little or no proof is backed by the whole business's
evidence (discounted) when that points the same way; a column that disagrees with the business keeps
its own score. With no evidence anywhere the order stays open and ambiguous values are held.
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

BORROW_DISCOUNT = 0.95


@dataclass(frozen=True)
class Parsed:
    value: object | None
    issue: str | None = None


_CURRENCY = re.compile(r"^(?:₦|NGN|N|#)\s?|\s?(?:naira|NGN|₦|/-|/=)$", re.IGNORECASE)
_NUMBER = re.compile(r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)$")
_GROUPED = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")


def parse_number(text: str | None, zero_words: Iterable[str] = ()) -> Parsed:
    t = (text or "").strip()
    if not t:
        return Parsed(None, "missing")
    if t.lower() in {z.lower() for z in zero_words}:
        return Parsed(0.0)
    negative = t.startswith("(") and t.endswith(")")
    if negative:
        t = t[1:-1].strip()
    t = _CURRENCY.sub("", t).strip()
    if _GROUPED.match(t):
        t = t.replace(",", "")
    t = t.replace(" ", "")
    if not _NUMBER.match(t):
        return Parsed(None, "unparseable_number")
    value = float(t)
    return Parsed(-value if negative else value)


def parse_money(text: str | None) -> Parsed:
    return parse_number(text)


_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
_MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})
_MONTHS["sept"] = 9
_MON = "|".join(sorted(_MONTHS, key=len, reverse=True))
_TIME = r"(?:[ T]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?"
_NUMERIC = re.compile(rf"^(\d{{1,4}})[/\-.](\d{{1,2}})[/\-.](\d{{1,4}}){_TIME}$")
_DAY_MON_YEAR = re.compile(rf"^(\d{{1,2}})(?:st|nd|rd|th)?[ \-]({_MON})\.?,?[ \-](\d{{2,4}})$", re.IGNORECASE)
_MON_DAY_YEAR = re.compile(rf"^({_MON})\.?[ \-](\d{{1,2}})(?:st|nd|rd|th)?,?[ \-](\d{{4}})$", re.IGNORECASE)
_MONTH_YEAR_NUM = re.compile(r"^(\d{1,2})[/\-.](\d{4})$")
_MONTH_YEAR_NAME = re.compile(rf"^({_MON})\.?[ \-,]+(\d{{2,4}})$", re.IGNORECASE)
_FIND_NAMED = re.compile(rf"\b\d{{1,2}}(?:st|nd|rd|th)?[ \-](?:{_MON})\.?,?[ \-]\d{{2,4}}\b", re.IGNORECASE)
_FIND_NUMERIC = re.compile(r"\b\d{1,4}[/\-.]\d{1,2}[/\-.]\d{2,4}\b")


def _year(text: str) -> int:
    y = int(text)
    if len(text) <= 2:
        y += 2000 if y < 70 else 1900
    return y


def _make(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def date_readings(text: str | None) -> dict[str, date]:
    """Every valid reading of a date text, keyed 'fixed', 'dmy' or 'mdy'. Empty when none is valid."""
    t = (text or "").strip()
    m = _NUMERIC.match(t)
    if m:
        a, b, c = m.groups()
        if len(a) == 4:
            d = _make(int(a), int(b), int(c))
            return {"fixed": d} if d else {}
        if len(c) not in (2, 4):
            return {}
        y = _year(c)
        out = {}
        dmy, mdy = _make(y, int(b), int(a)), _make(y, int(a), int(b))
        if dmy:
            out["dmy"] = dmy
        if mdy:
            out["mdy"] = mdy
        if dmy and mdy and dmy == mdy:
            return {"fixed": dmy}
        return out
    m = _DAY_MON_YEAR.match(t)
    if m:
        d = _make(_year(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1)))
        return {"fixed": d} if d else {}
    m = _MON_DAY_YEAR.match(t)
    if m:
        d = _make(_year(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2)))
        return {"fixed": d} if d else {}
    return {}


@dataclass(frozen=True)
class DateEvidence:
    dmy_only: int = 0
    mdy_only: int = 0
    ambiguous: int = 0
    fixed: int = 0
    invalid: int = 0

    @classmethod
    def of(cls, values: Iterable[str | None]) -> DateEvidence:
        counts = {"dmy_only": 0, "mdy_only": 0, "ambiguous": 0, "fixed": 0, "invalid": 0}
        for v in values:
            if not (v or "").strip():
                continue
            r = date_readings(v)
            if "fixed" in r:
                counts["fixed"] += 1
            elif "dmy" in r and "mdy" in r:
                counts["ambiguous"] += 1
            elif "dmy" in r:
                counts["dmy_only"] += 1
            elif "mdy" in r:
                counts["mdy_only"] += 1
            else:
                counts["invalid"] += 1
        return cls(**counts)

    def __add__(self, other: DateEvidence) -> DateEvidence:
        return DateEvidence(
            self.dmy_only + other.dmy_only,
            self.mdy_only + other.mdy_only,
            self.ambiguous + other.ambiguous,
            self.fixed + other.fixed,
            self.invalid + other.invalid,
        )


def _proof(d: int, m: int) -> tuple[str | None, float]:
    if d and m:
        lead = abs(d - m)
        return ("dmy" if d > m else "mdy" if m > d else None), (1 - 0.5**lead) * lead / (d + m)
    if d:
        return "dmy", 1 - 0.5**d
    if m:
        return "mdy", 1 - 0.5**m
    return None, 0.0


def score_date_order(column: DateEvidence, business: DateEvidence | None = None) -> tuple[str | None, float]:
    """(order, confidence) for a date column, borrowing the business's evidence if the column has none."""
    d, m = column.dmy_only, column.mdy_only
    if d and m:
        order, conf = _proof(d, m)
        return order, round(conf, 4)
    if column.ambiguous == 0:
        return ("dmy" if d else "mdy" if m else None), 1.0
    order, conf = _proof(d, m)
    if business is not None:
        b_order, b_conf = _proof(business.dmy_only, business.mdy_only)
        if b_order and (order is None or order == b_order):
            return b_order, round(max(conf, b_conf * BORROW_DISCOUNT), 4)
    return order, round(conf, 4)


def parse_date(text: str | None, order: str | None) -> Parsed:
    """A date under a resolved order ('dmy'/'mdy'), or None while the order is still open."""
    if not (text or "").strip():
        return Parsed(None, "missing")
    r = date_readings(text)
    if not r:
        return Parsed(None, "invalid_date")
    if "fixed" in r:
        return Parsed(r["fixed"])
    if order:
        return Parsed(r[order]) if order in r else Parsed(None, "invalid_date")
    if len(r) == 1:
        return Parsed(next(iter(r.values())))
    return Parsed(None, "ambiguous_date")


def _month_end(y: int, m: int) -> date | None:
    if not 1 <= m <= 12:
        return None
    return date(y, m, calendar.monthrange(y, m)[1])


def parse_month_end(text: str | None, order: str | None) -> Parsed:
    """Expiry-style dates: a month and year means the last day of that month; a full date is kept."""
    t = (text or "").strip()
    if not t:
        return Parsed(None, "missing")
    m = _MONTH_YEAR_NUM.match(t)
    if m:
        d = _month_end(int(m.group(2)), int(m.group(1)))
        return Parsed(d) if d else Parsed(None, "invalid_date")
    m = _MONTH_YEAR_NAME.match(t)
    if m:
        return Parsed(_month_end(_year(m.group(2)), _MONTHS[m.group(1).lower()]))
    return parse_date(t, order)


def find_date(text: str | None, order: str | None) -> date | None:
    """The first date written inside a line of text (a title such as 'Stock count as at 31 March 2024')."""
    for pattern in (_FIND_NAMED, _FIND_NUMERIC):
        for m in pattern.finditer(text or ""):
            got = parse_date(m.group(0), order)
            if got.value is not None:
                return got.value
    return None
