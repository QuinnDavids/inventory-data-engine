"""Where the engine keeps its runtime data.

Runtime data lives outside OneDrive on purpose: the warehouse file and landing copies
change often and sync clients lock files mid-write. Override with USPIRE_DATA_DIR.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA_DIR = Path.home() / "uspire-engine-data"


@dataclass(frozen=True)
class Paths:
    root: Path

    @property
    def sources(self) -> Path:
        return self.root / "sources"

    @property
    def answer_keys(self) -> Path:
        return self.root / "answer_keys"

    @property
    def landing(self) -> Path:
        return self.root / "landing"

    @property
    def review(self) -> Path:
        return self.root / "review"

    @property
    def warehouse_file(self) -> Path:
        return self.root / "warehouse" / "engine.duckdb"

    @property
    def output(self) -> Path:
        override = os.environ.get("USPIRE_OUTPUT_DIR")
        return Path(override) if override else PROJECT_ROOT / "output"


def get_paths(root: Path | str | None = None) -> Paths:
    if root is None:
        root = os.environ.get("USPIRE_DATA_DIR") or DEFAULT_DATA_DIR
    return Paths(Path(root))
