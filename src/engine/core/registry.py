from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from engine.config import PROJECT_ROOT, Paths

REGISTRY_FILE = PROJECT_ROOT / "config" / "businesses.yaml"


@dataclass(frozen=True)
class Business:
    business_id: str
    name: str
    type: str
    domain: str
    source: Path
    held_out: bool = False


def load_businesses(paths: Paths, registry_file: Path = REGISTRY_FILE) -> dict[str, Business]:
    data = yaml.safe_load(registry_file.read_text(encoding="utf-8"))
    out = {}
    for b in data["businesses"]:
        src = Path(b["source"])
        if not src.is_absolute():
            src = paths.sources / src
        out[b["business_id"]] = Business(
            b["business_id"], b["name"], b["type"], b["domain"], src, bool(b.get("held_out", False))
        )
    return out


def select_businesses(businesses: dict[str, Business], named: list[str] | None) -> list[str]:
    """Businesses named explicitly, else every business that is not held out."""
    if named:
        unknown = [b for b in named if b not in businesses]
        if unknown:
            raise KeyError(f"not in the registry: {unknown}")
        return list(named)
    return [b for b, v in businesses.items() if not v.held_out]
