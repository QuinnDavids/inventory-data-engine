"""Infer a conversion factor (1 carton = 24 pieces) from observed ratios, with a confidence score.

Domain-agnostic: the caller supplies ratios, e.g. the price written per carton divided by the price
per piece on the same date. The factor is the whole number most ratios agree with (within 3%).
Confidence = share of ratios that agree x (1 - 0.5^agreeing): one observation is never enough, and
scattered ratios stay low however many there are. A wrong factor silently corrupts stock, so anything
below the threshold waits for a person.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

TOLERANCE = 0.03


@dataclass(frozen=True)
class FactorGuess:
    factor: int | None
    confidence: float
    observations: int
    agreeing: int


def _agree(ratios: list[float], factor: int) -> int:
    return sum(abs(r / factor - 1) <= TOLERANCE for r in ratios)


def infer_factor(ratios: Iterable[float]) -> FactorGuess:
    rs = [r for r in ratios if r and r > 0]
    if not rs:
        return FactorGuess(None, 0.0, 0, 0)
    candidates = {max(1, round(r)) for r in rs}
    best = max(candidates, key=lambda f: (_agree(rs, f), -f))
    agreeing = _agree(rs, best)
    confidence = agreeing / len(rs) * (1 - 0.5**agreeing)
    return FactorGuess(best, round(confidence, 4), len(rs), agreeing)
