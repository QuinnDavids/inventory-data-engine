"""Run one held-out benchmark end to end in its own data folder and score it twice.

    python -m uv run python scripts/benchmark/run.py <profile> <data folder> [seed]

1. generate the profile's businesses (shop_<profile>, pharmacy_<profile>) into an empty data folder
2. run the engine with nobody answering anything; score -> results/<profile>_no_review.json
3. the owner (scripts/benchmark/owner.py, answers from the answer key only) answers the review file,
   `engine review` applies them; repeated until a round answers nothing new (at most 6 rounds)
4. gold and the Excel reports; score again -> results/<profile>_after_review.json
The live warehouse is never touched: everything goes to the data folder given.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]


def engine(*args: str, check: bool = True) -> str:
    out = subprocess.run(
        [sys.executable, "-m", "engine.cli", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if check and out.returncode != 0:
        raise SystemExit(f"engine {' '.join(args)} failed:\n{out.stdout}\n{out.stderr}")
    return out.stdout


def answered(data: Path, bid: str) -> int:
    path = data / "review" / bid / "mapping_review.csv"
    if not path.exists():
        return 0
    df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    return int((df.decision != "").sum())


def main(profile: str, data: str, seed: str = "42") -> None:
    data_dir = Path(data)
    if data_dir.exists() and any(data_dir.iterdir()):
        raise SystemExit(f"{data_dir} is not empty: the benchmark starts from nothing")
    os.environ["USPIRE_DATA_DIR"] = str(data_dir)
    os.environ["USPIRE_OUTPUT_DIR"] = str(ROOT / "output" / f"benchmark-{profile}")
    ids = [f"shop_{profile}", f"pharmacy_{profile}"]
    b = [x for bid in ids for x in ("-b", bid)]
    print(engine("generate", "--seed", seed, "--profile", profile))
    engine("run", *b)
    print(engine("benchmark", *b, "--out", str(ROOT / "results" / f"{profile}_no_review.json")))
    for rnd in range(1, 7):
        new = 0
        for bid in ids:
            before = answered(data_dir, bid)
            subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "benchmark" / "owner.py"), str(data_dir), bid],
                cwd=ROOT,
                check=True,
            )
            if answered(data_dir, bid) > before:
                new += 1
                engine("review", "-b", bid)
        print(f"round {rnd}: {new} businesses had new answers")
        if not new:
            break
    engine("gold", *b, "--no-check")
    engine("report", *b, check=False)
    print(engine("benchmark", *b, "--out", str(ROOT / "results" / f"{profile}_after_review.json")))


if __name__ == "__main__":
    main(*sys.argv[1:])
