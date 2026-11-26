"""Raw files and saved review answers in Supabase Storage.

Layout in the bucket, per business:
    <business_id>/blobs/<sha256>            one object per distinct file content (never overwritten)
    <business_id>/manifest.json             relative path -> content fingerprint (only ever grows)
    <business_id>/state/mapping_profile.json  review answers, so a fresh machine reuses them

Files are stored by fingerprint, so any file name works (Supabase limits the characters in object
names) and a file saved again is a new object, never a silent overwrite.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Protocol

import duckdb
import requests

from engine.config import PROJECT_ROOT
from engine.core.profile import ensure_profile
from engine.core.scan import scan

DEFAULT_BUCKET = "raw-files"
_RETRY_STATUS = {429, 500, 502, 503, 504}


class CloudError(RuntimeError):
    pass


class ObjectStore(Protocol):
    def put(self, path: str, data: bytes, *, overwrite: bool = False) -> bool: ...

    def get(self, path: str) -> bytes | None: ...


def load_dotenv(path: Path | None = None) -> None:
    """Fill os.environ from the project's .env for names not already set (a git-ignored file)."""
    path = path or PROJECT_ROOT / ".env"
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            name, value = line.split("=", 1)
            os.environ.setdefault(name.strip(), value.strip().strip('"').strip("'"))


class Storage:
    """Supabase Storage over its REST interface (the secret key goes in the `apikey` header)."""

    def __init__(
        self, url: str, key: str, bucket: str = DEFAULT_BUCKET, retries: int = 4, pause: float = 2.0
    ):
        self.base = f"{url.rstrip('/')}/storage/v1/object/{bucket}"
        self.headers = {"apikey": key}
        self.retries = retries
        self.pause = pause

    @classmethod
    def from_env(cls) -> Storage:
        load_dotenv()
        url, key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SERVICE_KEY")
        if not url or not key:
            raise CloudError(
                "SUPABASE_URL and SUPABASE_SERVICE_KEY must be set (in .env or the environment)."
            )
        return cls(url, key, os.environ.get("SUPABASE_BUCKET", DEFAULT_BUCKET))

    def _send(self, method: str, path: str, **kwargs) -> requests.Response:
        last = ""
        for attempt in range(self.retries):
            try:
                r = requests.request(
                    method,
                    f"{self.base}/{path}",
                    headers={**self.headers, **kwargs.pop("headers", {})},
                    timeout=60,
                    **kwargs,
                )
            except requests.ConnectionError as exc:
                last = str(exc)
            else:
                if r.status_code not in _RETRY_STATUS:
                    return r
                last = f"{r.status_code} {r.text[:120]}"
            if attempt + 1 < self.retries:
                time.sleep(self.pause * (attempt + 1))
        raise CloudError(f"Supabase {method} {path} kept failing: {last}")

    def put(self, path: str, data: bytes, *, overwrite: bool = False) -> bool:
        """Store the bytes. False (nothing written) when the object exists and overwrite is off."""
        r = self._send(
            "POST",
            path,
            data=data,
            headers={
                "x-upsert": "true" if overwrite else "false",
                "Content-Type": "application/octet-stream",
            },
        )
        if r.ok:
            return True
        if not overwrite and (r.status_code == 409 or (r.status_code == 400 and "Duplicate" in r.text)):
            return False
        raise CloudError(f"Supabase would not store {path}: {r.status_code} {r.text[:200]}")

    def get(self, path: str) -> bytes | None:
        r = self._send("GET", path)
        if r.status_code in (400, 404) and ("not_found" in r.text.lower() or "not found" in r.text.lower()):
            return None
        if not r.ok:
            raise CloudError(f"Supabase would not return {path}: {r.status_code} {r.text[:200]}")
        return r.content


@dataclass
class PushResult:
    files: int = 0
    uploaded: int = 0
    already_there: int = 0
    ignored: int = 0


@dataclass
class PullResult:
    files: int = 0
    written: int = 0
    already_there: int = 0
    conflicts: list[str] = field(default_factory=list)


def load_manifest(store: ObjectStore, business_id: str) -> dict[str, dict]:
    raw = store.get(f"{business_id}/manifest.json")
    return json.loads(raw) if raw else {}


def push_raw(store: ObjectStore, business_id: str, source_root: Path) -> PushResult:
    """Copy a business's files up. Read-only on the source; existing contents are never overwritten."""
    scanned = scan(source_root)
    manifest = load_manifest(store, business_id)
    result = PushResult(files=len(scanned.files), ignored=len(scanned.ignored))
    for f in scanned.files:
        if store.put(f"{business_id}/blobs/{f.sha256}", f.abs_path.read_bytes()):
            result.uploaded += 1
        else:
            result.already_there += 1
        manifest[f.rel_path] = {"sha256": f.sha256, "size_bytes": f.size_bytes, "mtime": f.mtime.isoformat()}
    store.put(
        f"{business_id}/manifest.json",
        json.dumps(manifest, indent=1, sort_keys=True).encode(),
        overwrite=True,
    )
    return result


def _inside(root: Path, rel: str) -> Path | None:
    target = (root / rel).resolve()
    return target if target.is_relative_to(root.resolve()) and rel and not Path(rel).is_absolute() else None


def pull_raw(store: ObjectStore, business_id: str, dest_root: Path) -> PullResult:
    """Restore a business's files into dest_root. A file already there with other content is left alone and
    reported as a conflict (the folder the engine reads is never overwritten)."""
    manifest = load_manifest(store, business_id)
    if not manifest:
        raise CloudError(
            f"Nothing stored for {business_id}: run `engine cloud push-raw -b {business_id}` first."
        )
    result = PullResult(files=len(manifest))
    for rel, entry in sorted(manifest.items()):
        target = _inside(dest_root, rel)
        if target is None:
            raise CloudError(f"Refusing path outside the business folder: {rel!r}")
        if target.exists():
            if hashlib.sha256(target.read_bytes()).hexdigest() == entry["sha256"]:
                result.already_there += 1
            else:
                result.conflicts.append(rel)
            continue
        data = store.get(f"{business_id}/blobs/{entry['sha256']}")
        if data is None:
            raise CloudError(f"{rel}: its stored copy is missing from the bucket")
        if hashlib.sha256(data).hexdigest() != entry["sha256"]:
            raise CloudError(f"{rel}: the downloaded copy does not match its fingerprint")
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".part")
        tmp.write_bytes(data)
        tmp.replace(target)
        stamp = datetime.fromisoformat(entry["mtime"]).timestamp()
        os.utime(target, (stamp, stamp))
        result.written += 1
    return result


STATE_COLUMNS = ["business_id", "decision_type", "decision_key", "value", "confirmed_at", "note"]


def save_state(store: ObjectStore, con: duckdb.DuckDBPyConnection, business_id: str) -> int:
    """Save the confirmed review answers, keeping any already saved that this warehouse lacks (answers only
    ever grow, so a warehouse that never loaded them cannot wipe them). Returns how many are saved."""
    ensure_profile(con)
    rows = con.execute(
        f"SELECT {', '.join(STATE_COLUMNS)} FROM ops.mapping_profile WHERE business_id = ? ORDER BY ALL",
        [business_id],
    ).fetchall()
    path = f"{business_id}/state/mapping_profile.json"
    saved = {}
    for row in json.loads(store.get(path) or "[]"):
        saved[(row["decision_type"], row["decision_key"])] = row
    for row in rows:
        values = (str(v) if isinstance(v, datetime) else v for v in row)
        record = dict(zip(STATE_COLUMNS, values, strict=True))
        saved[(record["decision_type"], record["decision_key"])] = record
    payload = [saved[k] for k in sorted(saved)]
    store.put(path, json.dumps(payload, indent=1).encode(), overwrite=True)
    return len(payload)


def load_state(store: ObjectStore, con: duckdb.DuckDBPyConnection, business_id: str) -> int:
    """Restore saved review answers the warehouse does not already have (answers already here win)."""
    ensure_profile(con)
    raw = store.get(f"{business_id}/state/mapping_profile.json")
    if not raw:
        return 0
    added = 0
    for row in json.loads(raw):
        if row["business_id"] != business_id:
            raise CloudError(f"Saved answers for {row['business_id']!r} found under {business_id!r}")
        values = [row[c] for c in STATE_COLUMNS]
        values[4] = datetime.fromisoformat(values[4])
        inserted = con.execute(
            "INSERT INTO ops.mapping_profile VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING RETURNING 1",
            values,
        ).fetchone()
        added += inserted is not None
    return added
