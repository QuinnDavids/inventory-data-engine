"""Find the real header row in a messy sheet, with a confidence score. Never guesses.

Domain-agnostic: it uses no header vocabulary (that belongs to a domain pack and to Phase 4 column
matching). It reads only the shape of the sheet, so header names it has never seen work the same.

How a row is scored as the header (each factor is 0..1, the score is their product):
  labels     share of its non-empty cells that are words, not numbers / dates / money / codes
  distinct   its labels are all different
  cover      share of the data below that sits under one of its cells (no unlabelled data columns)
  fit        share of its cells with data below them (weighted half)
  contrast   in the columns where the data below is typed (numbers, dates, money, codes),
             this row has a word instead. This is what separates a header from a data row.
             No typed column at all gives 0.5: there is no evidence either way.
  support    at least 3 data rows below it

Confidence = best score - best competing score among the rows above it and the 3 rows below it.
A row with exactly the same text as the header (a repeated header) does not compete.

Outcomes per sheet:
  detected      confidence >= threshold
  continued     a PDF page with no header of its own whose columns line up with the previous page's
                table (a table split across pages)
  needs_review  a best guess is stored but a person must confirm it: low confidence, a second
                different header-like row further down (two tables in one sheet), no data rows, or
                a column with data but no header (checked outright, whatever the confidence)
  no_table      no row with 2 or more filled cells (e.g. title paragraphs)
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from engine.core.readers import RawRow

DETECTOR_VERSION = "1"
HEADER_THRESHOLD = 0.85
BODY_ROWS = 20
MIN_SUPPORT = 3
TYPED_SHARE = 0.6
SECOND_HEADER_SCORE = 0.5
COMPETE_BELOW = 3

_MONTH = (
    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec|january|february|march|april|june|july"
    r"|august|september|october|november|december)"
)
_DATE_PATTERNS = [
    re.compile(r"^\d{1,4}[/\-.]\d{1,2}[/\-.]\d{1,4}(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?$"),
    re.compile(r"^\d{1,2}[/\-.]\d{4}$"),
    re.compile(rf"^(?:\d{{1,2}}(?:st|nd|rd|th)?[ \-])?{_MONTH}\.?[ \-,]+\d{{2,4}}$", re.IGNORECASE),
    re.compile(rf"^{_MONTH}\.?[ \-]\d{{1,2}},? \d{{4}}$", re.IGNORECASE),
]
_NUMBER = re.compile(r"^[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)?(?:\.\d+)?$")
_CURRENCY = re.compile(r"^(?:₦|NGN|N|#|\$|£|€)\s?|\s?(?:naira|NGN|₦)$", re.IGNORECASE)
_CODE = re.compile(r"^(?=.*\d)(?=.*[A-Za-z])[A-Za-z0-9\-_/.]+$")
_LETTER = re.compile(r"[A-Za-zÀ-ɏ]")


def classify(cell: str) -> str:
    """'' for empty, 'typed' for number / date / money / code / symbols, 'label' for words."""
    s = cell.strip()
    if not s:
        return ""
    if any(p.match(s) for p in _DATE_PATTERNS):
        return "typed"
    bare = _CURRENCY.sub("", s).strip()
    if bare and any(ch.isdigit() for ch in bare) and _NUMBER.match(bare.replace(" ", "")):
        return "typed"
    if _CODE.match(s):
        return "typed"
    if not _LETTER.search(s):
        return "typed"
    return "label"


@dataclass
class Layout:
    sheet: str
    status: str
    header_row: int | None = None
    header_cells: list[str] = field(default_factory=list)
    data_start_row: int | None = None
    confidence: float = 0.0
    runner_up_row: int | None = None
    runner_up_score: float = 0.0
    reason: str = ""
    typed_cols: frozenset[int] = frozenset()


@dataclass
class _Row:
    row: int
    cells: list[str]
    kinds: list[str]

    @property
    def filled(self) -> list[int]:
        return [c for c, k in enumerate(self.kinds) if k]

    def norm(self) -> tuple[str, ...]:
        return tuple(c.strip().lower() for c in self.cells)


def _typed_columns(body: list[_Row]) -> frozenset[int]:
    counts: dict[int, list[int]] = {}
    for r in body:
        for c in r.filled:
            counts.setdefault(c, [0, 0])
            counts[c][0] += 1
            counts[c][1] += r.kinds[c] == "typed"
    return frozenset(c for c, (n, typed) in counts.items() if n >= len(body) / 2 and typed / n >= TYPED_SHARE)


def _score(rows: list[_Row], i: int) -> tuple[float, frozenset[int]]:
    r = rows[i]
    cols = r.filled
    if len(cols) < 2:
        return 0.0, frozenset()
    body = rows[i + 1 : i + 1 + BODY_ROWS]
    if not body:
        return 0.0, frozenset()
    labels = sum(r.kinds[c] == "label" for c in cols) / len(cols)
    distinct = len({r.cells[c].strip().lower() for c in cols}) / len(cols)
    col_set = set(cols)
    body_cells = [c for b in body for c in b.filled]
    cover = sum(c in col_set for c in body_cells) / len(body_cells) if body_cells else 0.0
    with_data = set(body_cells)
    fit = sum(c in with_data for c in cols) / len(cols)
    typed = _typed_columns(body)
    if typed:
        contrast = sum(c < len(r.kinds) and r.kinds[c] == "label" for c in typed) / len(typed)
    else:
        contrast = 0.5
    support = min(1.0, len(body) / MIN_SUPPORT)
    return labels * distinct * cover * (0.5 + 0.5 * fit) * contrast * support, typed


def detect_sheet(sheet: str, raw: list[RawRow], threshold: float = HEADER_THRESHOLD) -> Layout:
    rows = [
        _Row(r.row, r.cells, [classify(c) for c in r.cells])
        for r in sorted(raw, key=lambda x: x.row)
        if any(c.strip() for c in r.cells)
    ]
    if not any(len(r.filled) >= 2 for r in rows):
        return Layout(sheet, "no_table", reason="no row with 2 or more filled cells")

    scored = [_score(rows, i) for i in range(len(rows))]
    best = max(range(len(rows)), key=lambda i: (scored[i][0], -i))
    q_best, typed = scored[best]
    head = rows[best]

    competitors = [
        i
        for i in range(0, min(len(rows), best + 1 + COMPETE_BELOW))
        if i != best and rows[i].norm() != head.norm()
    ]
    runner = max(competitors, key=lambda i: scored[i][0], default=None)
    q_runner = scored[runner][0] if runner is not None else 0.0
    confidence = round(max(0.0, q_best - q_runner), 4)

    layout = Layout(
        sheet,
        "needs_review",
        header_row=head.row,
        header_cells=list(head.cells),
        data_start_row=head.row + 1,
        confidence=confidence,
        runner_up_row=rows[runner].row if runner is not None else None,
        runner_up_score=round(q_runner, 4),
        typed_cols=typed,
    )
    detail = f"row {head.row} scores {q_best:.2f}"
    if runner is not None:
        detail += f", next best row {rows[runner].row} scores {q_runner:.2f}"

    if q_best == 0.0:
        layout.reason = "no row looks like a header over data rows"
        return layout
    later = [
        rows[i].row
        for i in range(best + 1 + COMPETE_BELOW, len(rows))
        if scored[i][0] >= SECOND_HEADER_SCORE and rows[i].norm() != head.norm()
    ]
    if later:
        layout.reason = f"{detail}; another header-like row at {later[:5]} (two tables in one sheet?)"
        return layout
    if best + 1 >= len(rows):
        layout.reason = f"{detail}; no data rows under it"
        return layout
    body = rows[best + 1 : best + 1 + BODY_ROWS]
    head_cols = set(head.filled)
    unlabelled = sorted(
        c for c in {c for b in body for c in b.filled} - head_cols if sum(c in b.filled for b in body) >= 2
    )
    if unlabelled:
        layout.reason = f"{detail}; data in column(s) {[c + 1 for c in unlabelled]} has no header"
        return layout
    if confidence >= threshold:
        layout.status = "detected"
    layout.reason = detail
    return layout


def _page_no(sheet: str) -> int:
    m = re.fullmatch(r"page(\d+)", sheet)
    return int(m.group(1)) if m else -1


def _continue_page(layout: Layout, raw: list[RawRow], prev: Layout, threshold: float) -> Layout:
    rows = [
        _Row(r.row, r.cells, [classify(c) for c in r.cells])
        for r in sorted(raw, key=lambda x: x.row)
        if any(c.strip() for c in r.cells)
    ]
    want = tuple(c.strip().lower() for c in prev.header_cells)
    for r in rows[:3]:
        if r.norm() == want:
            layout.status, layout.header_row, layout.header_cells = "detected", r.row, list(r.cells)
            layout.data_start_row, layout.confidence = r.row + 1, prev.confidence
            layout.reason = f"row {r.row} repeats the header of the previous page"
            return layout
    if not rows or not prev.typed_cols:
        return layout
    width = len(prev.header_cells)
    if any(max(r.filled, default=0) >= width for r in rows):
        return layout
    typed = _typed_columns(rows)
    overlap = len(typed & prev.typed_cols) / len(typed | prev.typed_cols)
    support = min(1.0, len(rows) / MIN_SUPPORT)
    confidence = round(prev.confidence * overlap * support, 4)
    if confidence < threshold:
        layout.reason += f"; could continue the previous page's table but only at {confidence:.2f}"
        return layout
    return Layout(
        layout.sheet,
        "continued",
        header_row=None,
        header_cells=list(prev.header_cells),
        data_start_row=rows[0].row,
        confidence=confidence,
        reason="no header on this page; columns line up with the previous page's table",
        typed_cols=typed,
    )


def detect_file(fmt: str, raw: list[RawRow], threshold: float = HEADER_THRESHOLD) -> list[Layout]:
    by_sheet: dict[str, list[RawRow]] = {}
    for r in raw:
        by_sheet.setdefault(r.sheet, []).append(r)
    layouts = {s: detect_sheet(s, rows, threshold) for s, rows in by_sheet.items()}
    if fmt == "pdf":
        prev = None
        for s in sorted((s for s in layouts if _page_no(s) > 0), key=_page_no):
            if layouts[s].status in ("needs_review", "no_table") and prev is not None:
                layouts[s] = _continue_page(layouts[s], by_sheet[s], prev, threshold)
            prev = layouts[s] if layouts[s].status in ("detected", "continued") else None
    return list(layouts.values())
