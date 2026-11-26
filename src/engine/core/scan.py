"""Stage 1a, scan: walk a business's folder read-only and fingerprint every file.

Files are only ever opened in binary read mode. Nothing here writes to the source.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

IGNORED_NAMES = {"thumbs.db", "desktop.ini", ".ds_store"}


@dataclass(frozen=True)
class ScannedFile:
    rel_path: str
    abs_path: Path
    size_bytes: int
    mtime: datetime
    sha256: str


@dataclass
class ScanResult:
    files: list[ScannedFile]
    ignored: list[str]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def is_ignored(path: Path) -> bool:
    name = path.name
    return name.lower() in IGNORED_NAMES or name.startswith("~$") or name.startswith(".")


def scan(source_root: Path) -> ScanResult:
    if not source_root.is_dir():
        raise FileNotFoundError(f"Source folder not found: {source_root}")
    files: list[ScannedFile] = []
    ignored: list[str] = []
    for p in sorted(source_root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(source_root).as_posix()
        if is_ignored(p) or any(part.startswith(".") for part in p.relative_to(source_root).parts[:-1]):
            ignored.append(rel)
            continue
        st = p.stat()
        files.append(ScannedFile(rel, p, st.st_size, datetime.fromtimestamp(st.st_mtime), sha256_file(p)))
    return ScanResult(files, ignored)
