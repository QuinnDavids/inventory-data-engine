"""Stage list, command building and failure alerts for the Airflow DAG.

Standard library only: the DAG runs in Airflow's own Python, the engine in its own virtualenv, so each
stage is a subprocess call to the `engine` command. Kept free of Airflow imports so the normal test
suite can import it.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

BUSINESS_ID = re.compile(r"^[a-z0-9_]+$")
BOX_DRAWING = re.compile(r"[─-╿❯]")


@dataclass(frozen=True)
class Stage:
    name: str
    retries: int


STAGES = (
    Stage("ingest", retries=2),
    Stage("bronze", retries=2),
    Stage("silver", retries=1),
    Stage("validate", retries=0),
    Stage("gold", retries=0),
    Stage("report", retries=2),
)


class StageFailed(RuntimeError):
    pass


def check_businesses(businesses: list[str] | None) -> list[str]:
    ids = list(businesses or [])
    bad = [b for b in ids if not BUSINESS_ID.match(str(b))]
    if bad:
        raise ValueError(f"Not a business id: {bad}. Use ids from config/businesses.yaml, e.g. shop_dev.")
    return ids


def stage_argv(stage: str, businesses: list[str] | None = None, engine: str | None = None) -> list[str]:
    argv = [engine or os.environ.get("UE_ENGINE_BIN", "engine"), stage]
    for b in check_businesses(businesses):
        argv += ["-b", b]
    return argv


def run_stage(stage: str, businesses: list[str] | None = None) -> None:
    argv = stage_argv(stage, businesses)
    print(f"$ {' '.join(argv)}", flush=True)
    proc = subprocess.Popen(
        argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace"
    )
    assert proc.stdout is not None
    tail: list[str] = []
    for line in proc.stdout:
        sys.stdout.write(line)
        sys.stdout.flush()
        text = BOX_DRAWING.sub("", line).strip()
        if text:
            tail = (tail + [text])[-3:]
    code = proc.wait()
    if code:
        raise StageFailed(f"engine {stage} exited with code {code}: " + " | ".join(tail))


def alert_text(context: dict) -> str:
    ti = context.get("task_instance")
    exc = context.get("exception")
    return (
        f"U-Spire pipeline: stage '{getattr(ti, 'task_id', '?')}' failed in run "
        f"{getattr(ti, 'run_id', '?')} (attempt {getattr(ti, 'try_number', '?')}). {exc or ''}".strip()
    )


def alert_on_failure(context: dict) -> None:
    """Append the failure to <data>/alerts/alerts.jsonl; also post it if UE_ALERT_WEBHOOK_URL is set."""
    text = alert_text(context)
    data_dir = Path(os.environ.get("USPIRE_DATA_DIR", "/data"))
    record = {"at": datetime.now(UTC).isoformat(timespec="seconds"), "text": text}
    try:
        (data_dir / "alerts").mkdir(parents=True, exist_ok=True)
        with (data_dir / "alerts" / "alerts.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
    except OSError as exc:
        print(f"ALERT could not be written to {data_dir / 'alerts'}: {exc}", file=sys.stderr)
    print(f"ALERT {text}", file=sys.stderr, flush=True)
    url = os.environ.get("UE_ALERT_WEBHOOK_URL")
    if url:
        req = urllib.request.Request(
            url,
            data=json.dumps({"text": text, "content": text}).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            urllib.request.urlopen(req, timeout=10).close()
        except OSError as exc:
            print(f"ALERT webhook failed: {exc}", file=sys.stderr)
