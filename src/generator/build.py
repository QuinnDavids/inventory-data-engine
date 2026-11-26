"""Generate a messy business folder plus its answer key.

sources/<profile>/<Business Folder>/...      what the engine pulls from (treated as read-only)
answer_keys/<business_id>/*.csv               the true clean tables
answer_keys/<business_id>/row_truth.csv       what every physical row in every file is
answer_keys/<business_id>/header_truth.csv    which field each column heading written is
answer_keys/<business_id>/unit_truth.csv      which unit each unit word written is
answer_keys/<business_id>/manifest.json       seed, profile, file fingerprints
"""

from __future__ import annotations

import csv
import hashlib
import json
import random
import shutil
from datetime import date
from pathlib import Path

from generator.catalog import BUSINESSES
from generator.profiles import PROFILES
from generator.render import RowLog
from generator.simulate import SIMULATORS, Truth
from generator.writers import WRITERS, Ctx


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _cell(v: object) -> object:
    if isinstance(v, date):
        return v.isoformat()
    if v is None:
        return ""
    return v


def write_table(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    cols = [k for k in rows[0] if not k.startswith("_")]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in rows:
            w.writerow([_cell(r.get(k)) for k in cols])


def business_id(kind: str, profile: str) -> str:
    return f"{kind}_{profile}"


def generate_business(kind: str, profile_name: str, seed: int, sources: Path, answer_keys: Path) -> dict:
    spec = BUSINESSES[kind]
    profile = PROFILES[profile_name]
    bid = business_id(kind, profile_name)
    sim_rng = random.Random(f"{seed}:{bid}:sim")
    truth: Truth = SIMULATORS[kind](bid, spec, sim_rng)

    root = sources / profile_name / spec.folder
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)
    log = RowLog(bid)
    ctx = Ctx(random.Random(f"{seed}:{bid}:mess"), profile, truth, log, root)
    for writer in WRITERS[kind]:
        writer(ctx)

    key_dir = answer_keys / bid
    if key_dir.exists():
        shutil.rmtree(key_dir)
    for table in Truth.TABLES:
        write_table(key_dir / f"{table}.csv", getattr(truth, table))
    write_table(key_dir / "row_truth.csv", log.rows)
    write_table(
        key_dir / "header_truth.csv", [{"header": h, "field": f} for h, f in sorted(ctx.header_truth)]
    )
    write_table(key_dir / "unit_truth.csv", [{"word": w, "unit": u} for w, u in sorted(ctx.unit_truth)])

    files = sorted(p for p in root.rglob("*") if p.is_file())
    kinds: dict[str, int] = {}
    for r in log.rows:
        kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
    manifest = {
        "business_id": bid,
        "business_name": spec.name,
        "type": kind,
        "profile": profile_name,
        "seed": seed,
        "source_root": str(root),
        "files": [
            {"rel_path": p.relative_to(root).as_posix(), "bytes": p.stat().st_size, "sha256": sha256_file(p)}
            for p in files
        ],
        "row_counts": kinds,
        "table_counts": {t: len(getattr(truth, t)) for t in Truth.TABLES},
    }
    (key_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def generate(
    seed: int, profile: str, sources: Path, answer_keys: Path, kinds: tuple[str, ...] = ("shop", "pharmacy")
) -> list[dict]:
    return [generate_business(k, profile, seed, sources, answer_keys) for k in kinds]
