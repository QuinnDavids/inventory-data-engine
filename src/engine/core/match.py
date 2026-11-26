"""Match a sheet's columns to a domain pack's fields, and choose what kind of record the sheet holds.

Domain-agnostic: the fields, synonyms and kinds come from a domain pack (engine.domains.<pack>).

Column score (0..1) for a header against a field = the best of, over the field's synonyms:
  1.0   the header, normalised, equals the synonym
  0.95  the header holds every word of the synonym and its other words are filler ("Qty Sold")
  ratio rapidfuzz similarity of the two strings, with and without spaces (catches typos)

Columns are assigned greedily, strongest pair first; each field is used once per sheet.
Confidence = score - max(0, MARGIN - (score - rival)), where rival is the best competing score: the
header's next-best field, or another header's score for the same field. A clear winner keeps its
score; a close call loses confidence. A header whose best score is under UNMATCHED_BELOW is "no
field": certain at or under UNMATCHED_SURE (unrelated strings score about 0.5-0.6 by chance), less
certain in between. Below MATCH_THRESHOLD a person confirms.

Values: a heading is only half the evidence, so each column's values are checked too (check_values).
A column matched to a field must have at least VALUE_FIT of its filled cells of that field's type (a
quantity column holds numbers, a serial-number column numbers, a unit column short words, a date column
dates); otherwise its confidence drops under the threshold and a person decides, shown an example. A
column no field fits that is mostly filled is not dropped quietly: a person says what it is. With fewer
than MIN_VALUES filled cells the values prove nothing either way and the heading alone decides.

Kind choice: each kind needs certain fields (any-of groups) and some fields rule it out.
A kind that qualifies scores
  BASE + signature fields present + CUE_WEIGHT if its cue words appear in the file path, sheet name or
  title lines - fields that argue against it.
Confidence = 1 - exp(-(best - runner-up)), runner-up 0 when no other kind qualifies. When the chosen
kind's own cue words are absent but another kind's are present (a sheet named "Damages" whose columns
look like sales), the sheet's name and its columns disagree, so the confidence drops under the
threshold and a person decides.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from rapidfuzz import fuzz

from engine.core.values import date_readings, parse_month_end, parse_number

MATCH_THRESHOLD = 0.85
MARGIN = 0.2
CONTAINS_SCORE = 0.95
UNMATCHED_BELOW = 0.75
UNMATCHED_SURE = 0.6
KIND_BASE = 2.0
CUE_WEIGHT = 2.0
VALUE_FIT = 0.8
MIN_VALUES = 3
FILLED_SHARE = 0.5

FILLER = frozenset(
    {"of", "the", "name", "sold", "bought", "received", "per", "each", "n", "ngn", "naira", "time", "in"}
)


@dataclass(frozen=True)
class FieldSpec:
    name: str
    synonyms: tuple[str, ...]
    value_type: str = "text"


@dataclass(frozen=True)
class KindSpec:
    name: str
    required: tuple[tuple[str, ...], ...]
    signature: tuple[str, ...] = ()
    against: tuple[str, ...] = ()
    cues: tuple[str, ...] = ()
    excludes: tuple[str, ...] = ()


@dataclass(frozen=True)
class ColumnMatch:
    index: int
    header: str
    field: str | None
    score: float
    confidence: float
    best_guess: str | None = None
    note: str = ""


@dataclass(frozen=True)
class KindChoice:
    kind: str | None
    confidence: float
    runner_up: str | None = None
    scores: dict[str, float] = field(default_factory=dict)
    note: str = ""


_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_PAREN = re.compile(r"\([^)]*\)")
_NON_ALNUM = re.compile(r"[^0-9a-z]+")


def normalise_header(text: str) -> str:
    text = _PAREN.sub(" ", text or "")
    text = _CAMEL.sub(" ", text).lower()
    return " ".join(_NON_ALNUM.sub(" ", text).split())


def _synonym_score(header: str, synonym: str) -> float:
    if header == synonym:
        return 1.0
    words, syn_words = header.split(), synonym.split()
    if words and set(syn_words) <= set(words) and set(words) - set(syn_words) <= FILLER:
        return CONTAINS_SCORE
    return (
        max(fuzz.ratio(header, synonym), fuzz.ratio(header.replace(" ", ""), synonym.replace(" ", ""))) / 100
    )


def score_header(header: str, fields: Sequence[FieldSpec]) -> dict[str, float]:
    h = normalise_header(header)
    if not h:
        return {f.name: 0.0 for f in fields}
    return {f.name: max(_synonym_score(h, normalise_header(s)) for s in f.synonyms) for f in fields}


def _unmatched_confidence(best: float) -> float:
    return round(min(1.0, max(0.0, (UNMATCHED_BELOW - best) / (UNMATCHED_BELOW - UNMATCHED_SURE))), 4)


def match_columns(headers: Sequence[str], fields: Sequence[FieldSpec]) -> list[ColumnMatch]:
    scores = [score_header(h, fields) for h in headers]
    pairs = sorted(
        ((s, i, f) for i, row in enumerate(scores) for f, s in row.items() if s >= UNMATCHED_BELOW),
        key=lambda p: (-p[0], p[1], p[2]),
    )
    taken_cols: dict[int, str] = {}
    taken_fields: set[str] = set()
    for _, i, f in pairs:
        if i not in taken_cols and f not in taken_fields:
            taken_cols[i] = f
            taken_fields.add(f)
    out = []
    for i, h in enumerate(headers):
        row = scores[i]
        ranked = sorted(row.items(), key=lambda kv: -kv[1])
        best_field, best = ranked[0] if ranked else (None, 0.0)
        f = taken_cols.get(i)
        if f is None:
            if not normalise_header(h):
                out.append(ColumnMatch(i, h, None, 0.0, 1.0))
            elif best >= UNMATCHED_BELOW:
                out.append(ColumnMatch(i, h, None, best, round(max(0.0, 1 - best), 4), best_field))
            else:
                out.append(ColumnMatch(i, h, None, best, _unmatched_confidence(best), best_field))
            continue
        s = row[f]
        rival = max([v for k, v in row.items() if k != f] + [0.0])
        rival = max([rival] + [scores[j][f] for j in range(len(headers)) if j != i])
        conf = s - max(0.0, MARGIN - (s - rival))
        out.append(ColumnMatch(i, h, f, s, round(max(0.0, conf), 4), f))
    return out


def _has_cue(context: str, cues: Iterable[str]) -> bool:
    padded = f" {context} "
    return any(f" {normalise_header(c)} " in padded for c in cues)


def choose_kind(present: set[str], context: str, kinds: Sequence[KindSpec]) -> KindChoice:
    ctx = normalise_header(context)
    scores: dict[str, float] = {}
    for k in kinds:
        if not all(any(f in present for f in group) for group in k.required):
            continue
        if any(f in present for f in k.excludes):
            continue
        score = KIND_BASE + sum(f in present for f in k.signature) - sum(f in present for f in k.against)
        if _has_cue(ctx, k.cues):
            score += CUE_WEIGHT
        scores[k.name] = score
    if not scores:
        return KindChoice(None, 0.0)
    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    best_kind, best = ranked[0]
    runner_kind, runner = ranked[1] if len(ranked) > 1 else (None, 0.0)
    runner = max(runner, 0.0)
    conf = 1 - math.exp(-(best - runner)) if best > runner else 0.0
    note = ""
    best_spec = next(k for k in kinds if k.name == best_kind)
    other = [k.name for k in kinds if k.name != best_kind and _has_cue(ctx, k.cues)]
    if other and not _has_cue(ctx, best_spec.cues):
        conf = min(conf, MATCH_THRESHOLD - 0.01)
        note = f"the columns look like {best_kind}, but the file or sheet name points to {', '.join(other)}"
    return KindChoice(best_kind, round(conf, 4), runner_kind, scores, note)


def _fits(value_type: str, text: str, zero_words: Iterable[str]) -> bool:
    if value_type in ("number", "money"):
        return parse_number(text, zero_words).value is not None
    if value_type == "serial":
        return parse_number(text).value is not None
    if value_type == "date":
        return bool(date_readings(text))
    if value_type == "month_date":
        return bool(date_readings(text)) or parse_month_end(text, None).value is not None
    if value_type == "unit":
        return any(c.isalpha() for c in text) and len(text) <= 20 and not date_readings(text)
    if value_type == "text":
        return any(c.isalpha() for c in text)
    return True


def check_values(
    matches: Sequence[ColumnMatch],
    rows: Sequence[Sequence[str]],
    fields: Sequence[FieldSpec],
    zero_words: Iterable[str] = (),
) -> list[ColumnMatch]:
    """Lower the confidence of a column whose values do not fit its field, or that holds unplaced values."""
    types = {f.name: f.value_type for f in fields}
    zero = tuple(zero_words)
    out = []
    for m in matches:
        cells = [r[m.index].strip() for r in rows if m.index < len(r) and r[m.index] and r[m.index].strip()]
        if len(cells) < MIN_VALUES:
            out.append(m)
            continue
        if m.field:
            vtype = types.get(m.field, "any")
            bad = [c for c in cells if not _fits(vtype, c, zero)]
            fit = 1 - len(bad) / len(cells)
            if fit < VALUE_FIT:
                note = f"only {fit:.0%} of its values look like a {m.field} ({vtype}), e.g. {bad[0]!r}"
                conf = round(min(m.confidence, MATCH_THRESHOLD - 0.01, fit), 4)
                m = ColumnMatch(m.index, m.header, m.field, m.score, conf, m.best_guess, note)
        elif len(cells) >= FILLED_SHARE * len(rows) and m.confidence >= MATCH_THRESHOLD:
            note = f"holds values such as {cells[0]!r} but no field fits its heading"
            m = ColumnMatch(m.index, m.header, None, m.score, MATCH_THRESHOLD - 0.01, m.best_guess, note)
        out.append(m)
    return out
