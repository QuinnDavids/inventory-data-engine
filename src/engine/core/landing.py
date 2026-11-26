"""Stage 1c, copy: content-addressed, write-once landing area.

Each file is stored as landing/<business_id>/<sha[:2]>/<sha256><ext>. The hash is
computed from the bytes actually copied, so a file that changes mid-copy is caught.
A landed file is made read-only and never overwritten.
"""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path


class SourceChangedDuringCopy(Exception):
    pass


def landing_path(landing_root: Path, business_id: str, sha256: str, suffix: str) -> Path:
    return landing_root / business_id / sha256[:2] / f"{sha256}{suffix.lower()}"


def land(src: Path, expected_sha256: str, landing_root: Path, business_id: str) -> Path:
    dest = landing_path(landing_root, business_id, expected_sha256, src.suffix)
    if dest.exists():
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    h = hashlib.sha256()
    with open(src, "rb") as fin, open(tmp, "wb") as fout:
        for chunk in iter(lambda: fin.read(1 << 20), b""):
            h.update(chunk)
            fout.write(chunk)
    if h.hexdigest() != expected_sha256:
        tmp.unlink()
        raise SourceChangedDuringCopy(f"{src} changed between scan and copy")
    os.replace(tmp, dest)
    os.chmod(dest, stat.S_IREAD)
    return dest
