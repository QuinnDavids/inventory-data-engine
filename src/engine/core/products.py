"""Product matching: which product each written item name is, without ever guessing.

Domain-agnostic. The domain pack supplies the names (with how many rows use each), which of them the
business lists itself (its own price list or stock counts), the size units it knows (g, ml, mg...),
evidence for product codes, and the confirmed answers saved in ops.mapping_profile.

A name is read into a key and its sizes:
  key    lower case, letters glued, numbers kept apart, and the sizes moved to the end: "PEAK MILK
         400 G", "Peak Milk 400g" and "400g Peak Milk" are all "peakmilk 400 g". Where a size is
         written is a habit, not part of the name. Same key = same product, confidence 1.
  sizes  every number with the size unit written after it (400 g, 80/480 mg, 7.5 cm). The pack can
         give each unit several spellings ("400 grams" is 400 g); the unit is kept in its standard
         form. Two names
         are only compared when their sizes agree: the same numbers in the same order, and the same
         unit wherever both name a known unit. Milo 400g and Milo 900g are never compared, so they
         are never merged, however alike the words are.

How alike two names with the same sizes are (likeness, 0..1):
  spelling  Damerau-Levenshtein similarity of the names as letters and digits only, sizes last (a
            swapped, doubled or dropped letter costs one edit)
  cut       a name cut short by an export (POS names cut at a fixed length) is compared with the same
            length of the longer name, if it keeps at least PREFIX_MIN_LENGTH characters and the cut
            does not go through a size. A size after the cut is hidden: it is not confirmed, so it
            counts as a rival at the same score (an unseen size could be another size). The cut is
            taken as written, so it is tried against every way the product has been written.

Products are built from the names the business lists (when it lists any; otherwise from every name),
most-used first. Each name is compared with the products found so far:
  confidence = likeness - max(0, MARGIN - (likeness - rival)), rival = the best likeness to any other
  product (the same rule as column matching). A clear winner keeps its score; a close call loses it.
  at or above the threshold  the same product, unless it is a spelling difference written too often
                             to be a slip (at least TYPO_HABIT_ROWS rows and more than TYPO_SHARE of
                             the product's rows): two spellings both in steady use are treated as two
                             products until a person says so. Below TYPO_HABIT_ROWS the counts prove
                             nothing either way, and the likeness alone decides
  CLOSE up to the threshold  near a product but not sure: waits for a person (review). CLOSE sits in
                             the middle of the gap seen on the dev businesses: different products
                             with the same size score up to 0.64 (Metformin / Ciprofloxacin 500mg
                             Tablets share "500mg tablets"), real slips score 0.875 and up
  below CLOSE                nothing is near: a product of its own if the business lists the name,
                             otherwise not on the list (the pack flags it as unknown)

Product codes: a code names one product. It takes the product its names match; when its names only
match a cut name shared by several products (two strengths cut to the same text), the pack's
evidence decides (for inventory: the price on the price list that day, and batch numbers seen
elsewhere): confidence = share of evidence that agrees x (1 - 0.5^agreeing), as for unit factors.
A row's code and name must agree; if they point to different products the row waits for a person.

Confirmed answers (decision types product_match, keyed by the name's key, and product_code, keyed by
the code) are {"product": key of a product's name} | {"new": true} | {"none": true}, and always win.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from rapidfuzz.distance import DamerauLevenshtein

from engine.core.match import MARGIN, MATCH_THRESHOLD

PREFIX_MIN_LENGTH = 8
CLOSE = 0.75
TYPO_SHARE = 0.25
TYPO_HABIT_ROWS = 5

_TOKEN = re.compile(r"\d+(?:[./]\d+)*|[a-z]+")


def _number(text: str) -> str:
    """'07.50' -> '7.5', '80/480' stays '80/480'."""
    parts = []
    for p in text.split("/"):
        whole, _, frac = p.partition(".")
        whole = whole.lstrip("0") or "0"
        frac = frac.rstrip("0")
        parts.append(f"{whole}.{frac}" if frac else whole)
    return "/".join(parts)


@dataclass(frozen=True)
class NameParts:
    key: str
    flat: str
    tidy: str
    sizes: tuple[tuple[str, str], ...]
    spans: tuple[tuple[int, int], ...]


def name_parts(name: str | None, size_units: Iterable[str] = ()) -> NameParts | None:
    """The key, the letters-and-digits form, and the sizes of a written name (None if it has none)."""
    if not name:
        return None
    tokens = _TOKEN.findall(str(name).lower())
    if not tokens:
        return None
    units = dict(size_units) if isinstance(size_units, Mapping) else {u: u for u in size_units}
    texts = [_number(t) if t[0].isdigit() else t for t in tokens]
    segments: list[str] = []
    flat, starts = "", []
    for t in texts:
        starts.append(len(flat))
        flat += t
        if t[0].isdigit() or not segments or segments[-1][0].isdigit():
            segments.append(t)
        else:
            segments[-1] += t
    sizes, spans, in_size = [], [], set()
    for i, t in enumerate(texts):
        if not t[0].isdigit():
            continue
        unit = units[texts[i + 1]] if i + 1 < len(texts) and texts[i + 1] in units else ""
        sizes.append((t, unit))
        in_size.add(i)
        if unit:
            in_size.add(i + 1)
        end = starts[i + 1] + len(unit) if unit else starts[i] + len(t)
        spans.append((starts[i], end))
    words = "".join(t for i, t in enumerate(texts) if i not in in_size)
    size_text = " ".join(f"{n} {u}".strip() for n, u in sizes)
    key = " ".join(x for x in (words, size_text) if x)
    tidy = words + "".join(n + u for n, u in sizes)
    if not words:
        key, tidy = " ".join(segments), flat
    return NameParts(key, flat, tidy, tuple(sizes), tuple(spans))


def sizes_agree(a: tuple[tuple[str, str], ...], b: tuple[tuple[str, str], ...]) -> bool:
    if len(a) != len(b):
        return False
    return all(na == nb and (not ua or not ub or ua == ub) for (na, ua), (nb, ub) in zip(a, b, strict=True))


@dataclass(frozen=True)
class Likeness:
    score: float
    how: str  # same | spelling | cut | none
    hidden_size: bool = False


NO_LIKENESS = Likeness(0.0, "none")


def likeness(a: NameParts, b: NameParts) -> Likeness:
    """How alike written name `a` is to name `b` (b may be the longer, uncut one)."""
    if a.key == b.key:
        return Likeness(1.0, "same")
    best = NO_LIKENESS
    if sizes_agree(a.sizes, b.sizes):
        best = Likeness(round(DamerauLevenshtein.normalized_similarity(a.tidy, b.tidy), 4), "spelling")
    cut = len(a.flat)
    if cut >= PREFIX_MIN_LENGTH and cut < len(b.flat):
        through = any(s < cut < e for s, e in b.spans)
        shown = tuple(sz for sz, (_, e) in zip(b.sizes, b.spans, strict=True) if e <= cut)
        if not through and sizes_agree(a.sizes, shown):
            score = round(DamerauLevenshtein.normalized_similarity(a.flat, b.flat[:cut]), 4)
            if score > best.score:
                best = Likeness(score, "cut", hidden_size=len(shown) < len(b.sizes))
    return best


def _variant_id(key: str) -> str:
    return "P" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:8]


@dataclass
class Product:
    variant_id: str
    key: str
    parts: NameParts
    listed: bool
    rows: int = 0
    names: Counter = field(default_factory=Counter)
    confirmed: bool = False
    forms: list[NameParts] = field(default_factory=list)

    def likeness(self, parts: NameParts) -> Likeness:
        """The best likeness of a name to any way this product has been written."""
        best = NO_LIKENESS
        for f in self.forms or [self.parts]:
            lk = likeness(parts, f)
            if lk.score > best.score or (lk.score == best.score and best.hidden_size and not lk.hidden_size):
                best = lk
        return best

    @property
    def name(self) -> str:
        return min(self.names.items(), key=lambda kv: (-kv[1], kv[0]))[0]

    @property
    def size(self) -> str:
        return " ".join(f"{n} {u}".strip() for n, u in self.parts.sizes)


@dataclass(frozen=True)
class Match:
    status: str  # matched | review | unlisted
    variant_id: str | None
    confidence: float
    method: str  # same | spelling | cut | code | code_evidence | confirmed | own | none
    candidates: tuple[tuple[str, float], ...] = ()
    note: str = ""


@dataclass
class _Spelling:
    key: str
    parts: NameParts
    rows: int
    names: Counter
    listed: bool


class Catalogue:
    """The business's products, and which product every written name (and product code) is."""

    def __init__(
        self,
        names: Mapping[str, int],
        listed: Iterable[str],
        size_units: Iterable[str] = (),
        threshold: float = MATCH_THRESHOLD,
        saved: Mapping[str, dict] | None = None,
    ):
        self.size_units = dict(size_units) if isinstance(size_units, Mapping) else tuple(size_units)
        self.threshold = threshold
        saved = dict(saved or {})
        listed_keys = {p.key for p in (name_parts(n, self.size_units) for n in listed) if p}
        self.spellings: dict[str, _Spelling] = {}
        for name, rows in names.items():
            p = name_parts(name, self.size_units)
            if p is None:
                continue
            s = self.spellings.get(p.key)
            if s is None:
                s = self.spellings[p.key] = _Spelling(p.key, p, 0, Counter(), p.key in listed_keys)
            s.rows += rows
            s.names[str(name).strip()] += rows
        self.has_list = any(s.listed for s in self.spellings.values())
        self.products: dict[str, Product] = {}
        self.matches: dict[str, Match] = {}
        self.codes: dict[str, Match] = {}

        order = sorted(self.spellings.values(), key=lambda s: (-s.rows, s.key))
        later = [s for s in order if "product" in saved.get(s.key, {})]
        for s in order:
            if saved.get(s.key, {}).get("new"):
                p = self._new_product(s, confirmed=True)
                self.matches[s.key] = Match("matched", p.variant_id, 1.0, "confirmed")
            elif saved.get(s.key, {}).get("none"):
                self.matches[s.key] = Match(
                    "unlisted", None, 1.0, "confirmed", note="confirmed not a product"
                )
        done = set(self.matches) | {s.key for s in later}
        for s in order:
            if s.key not in done and (s.listed or not self.has_list):
                self.matches[s.key] = self._place(s, may_found=True)
        for s in order:
            if s.key not in done and s.key not in self.matches:
                self.matches[s.key] = self._place(s, may_found=False)
        for s in later:
            target = self._product_for_key(saved[s.key]["product"])
            if target is None:
                self.matches[s.key] = Match(
                    "review",
                    None,
                    0.0,
                    "confirmed",
                    note=f"the confirmed product {saved[s.key]['product']!r} is not one of the products",
                )
            else:
                self._attach(s, target)
                self.matches[s.key] = Match("matched", target.variant_id, 1.0, "confirmed")

    # ------------------------------------------------------------------ building products

    def _new_product(self, s: _Spelling, confirmed: bool = False) -> Product:
        vid = _variant_id(s.key)
        p = Product(vid, s.key, s.parts, s.listed or not self.has_list or confirmed, confirmed=confirmed)
        self.products[vid] = p
        self._attach(s, p)
        return p

    def _attach(self, s: _Spelling, p: Product) -> None:
        p.rows += s.rows
        p.names.update(s.names)
        if not (s.listed or s.key == p.key):
            return  # only the business's own listed names become forms, so matches cannot drift
        for name in s.names:
            f = name_parts(name, self.size_units)
            if f is not None and f.flat not in {x.flat for x in p.forms}:
                p.forms.append(f)

    def _product_for_key(self, key: str) -> Product | None:
        p = name_parts(key, self.size_units)
        if p is None:
            return None
        for prod in self.products.values():
            if prod.key == p.key:
                return prod
        m = self.matches.get(p.key)
        if m and m.status == "matched":
            return self.products.get(m.variant_id)
        return None

    def _scores(self, parts: NameParts) -> list[tuple[Product, Likeness]]:
        out = [(p, p.likeness(parts)) for p in self.products.values()]
        return sorted((x for x in out if x[1].score > 0), key=lambda x: (-x[1].score, x[0].key))

    def _place(self, s: _Spelling, may_found: bool) -> Match:
        scores = self._scores(s.parts)
        candidates = tuple((p.variant_id, lk.score) for p, lk in scores if lk.score >= CLOSE)
        if not scores or scores[0][1].score < CLOSE:
            if may_found:
                p = self._new_product(s)
                return Match("matched", p.variant_id, 1.0, "own")
            near = f"closest listed item: {scores[0][0].name!r} at {scores[0][1].score:.2f}" if scores else ""
            return Match("unlisted", None, 0.0, "none", candidates, near or "nothing listed is close")
        best, lk = scores[0]
        rival = scores[1][1].score if len(scores) > 1 else 0.0
        conf = lk.score - max(0.0, MARGIN - (lk.score - rival))
        notes = []
        if len(scores) > 1 and lk.score - rival < MARGIN:
            notes.append(f"also like {scores[1][0].name!r} at {rival:.2f}")
        if lk.hidden_size:
            conf = min(conf, lk.score - MARGIN)
            notes.append(f"the size of {best.name!r} is cut off, so it is not confirmed")
        conf = round(max(conf, 0.0), 4)
        if lk.how == "spelling" and s.rows >= TYPO_HABIT_ROWS and s.rows > TYPO_SHARE * best.rows:
            notes.append(
                f"written {s.rows} times against {best.rows} for {best.name!r}: too often for a slip, "
                "so it may be another product"
            )
            conf = min(conf, round(self.threshold - 0.01, 4))
        if conf >= self.threshold:
            self._attach(s, best)
            return Match("matched", best.variant_id, conf, lk.how, candidates)
        if lk.score < self.threshold:
            notes.insert(0, f"only {lk.score:.2f} like {best.name!r}")
        return Match("review", best.variant_id, conf, lk.how, candidates, "; ".join(notes))

    # ------------------------------------------------------------------ using them

    def match(self, name: str | None) -> Match | None:
        p = name_parts(name, self.size_units)
        if p is None:
            return None
        m = self.matches.get(p.key)
        if m is None:
            s = _Spelling(p.key, p, 0, Counter({str(name).strip(): 0}), False)
            m = self._place(s, may_found=False)
            self.matches[p.key] = m
        return m

    def closest(self, name: str | None) -> tuple[float, str | None]:
        """Best likeness of a name to any listed product, and that product's name."""
        p = name_parts(name, self.size_units)
        if p is None:
            return 0.0, None
        best = (0.0, None)
        for prod in self.products.values():
            if not prod.listed:
                continue
            lk = prod.likeness(p)
            if lk.score > best[0]:
                best = (lk.score, prod.name)
        return best

    def resolve_codes(
        self,
        code_names: Mapping[str, Counter],
        votes: Mapping[str, Counter] | None = None,
        saved: Mapping[str, dict] | None = None,
    ) -> None:
        """Decide the product of each code from the names written with it, then from evidence."""
        votes, saved = votes or {}, saved or {}
        for code, names in code_names.items():
            if code in saved:
                target = self._product_for_key(saved[code].get("product", ""))
                self.codes[code] = (
                    Match("matched", target.variant_id, 1.0, "confirmed")
                    if target
                    else Match("review", None, 0.0, "confirmed", note="the confirmed product is not known")
                )
                continue
            ms = [m for m in (self.match(n) for n in names) if m is not None]
            sure = {m.variant_id for m in ms if m.status == "matched"}
            if len(sure) > 1:
                shown = ", ".join(sorted(self.products[v].name for v in sure))
                self.codes[code] = Match("review", None, 0.0, "code", note=f"one code written with {shown}")
                continue
            if sure and all(m.status == "matched" for m in ms):
                vid = sure.pop()
                self.codes[code] = Match("matched", vid, min(m.confidence for m in ms), "code")
                continue
            cands = set(sure) | {v for m in ms if m.status == "review" for v, _ in m.candidates}
            if not cands:
                self.codes[code] = Match("unlisted", None, 0.0, "code", note="its names are not on the list")
                continue
            got = votes.get(code, Counter())
            total = sum(got.values())
            agreeing = {v: n for v, n in got.items() if v in cands}
            if not total or not agreeing:
                shown = " or ".join(sorted(self.products[v].name for v in cands)) or "nothing listed"
                self.codes[code] = Match(
                    "review",
                    None,
                    0.0,
                    "code_evidence",
                    tuple((v, 0.0) for v in sorted(cands)),
                    f"could be {shown}; no evidence to tell",
                )
                continue
            vid = min(agreeing, key=lambda v: (-agreeing[v], v))
            n = agreeing[vid]
            conf = round(n / total * (1 - 0.5**n), 4)
            note = f"{n} of {total} pieces of evidence point to {self.products[vid].name!r}"
            status = "matched" if conf >= self.threshold else "review"
            self.codes[code] = Match(
                status, vid, conf, "code_evidence", tuple((v, 0.0) for v in sorted(cands)), note
            )

    def match_row(self, name: str | None, code: str | None) -> Match | None:
        """The product of one record: its code when the code is decided and agrees with the name."""
        nm = self.match(name)
        cm = self.codes.get(code) if code else None
        if cm is None or cm.status == "unlisted":
            return nm
        if cm.status == "review":
            return nm if nm is not None and nm.status != "review" else cm
        if nm is None:
            return cm
        if nm.status == "matched" and nm.variant_id != cm.variant_id:
            return Match(
                "review",
                cm.variant_id,
                0.0,
                "code",
                note=f"code {code} is {self.products[cm.variant_id].name!r} but the name is "
                f"{self.products[nm.variant_id].name!r}",
            )
        if nm.status == "matched":
            return Match("matched", cm.variant_id, min(nm.confidence, cm.confidence), nm.method)
        if nm.status == "review" and cm.variant_id in {v for v, _ in nm.candidates}:
            return cm
        return Match(
            "review",
            cm.variant_id,
            0.0,
            "code",
            note=f"code {code} is {self.products[cm.variant_id].name!r} but the name is not like it",
        )
