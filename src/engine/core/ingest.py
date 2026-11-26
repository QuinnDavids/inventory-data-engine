"""Stage 1, pull: scan -> compare with the manifest -> copy new or changed files to landing.

Status of each scanned file in this run:
  new        path and content never seen before          -> copied
  changed    path seen before with different content     -> copied (old version stays in landing)
  duplicate  content already landed under another path   -> not copied again
  unchanged  same path, same content                     -> nothing to do
Files that were in the manifest but are gone from the source are reported as missing.
Nothing is ever deleted.

Which version counts: a path's current version is the content seen there in the latest scan. An
older version of the same path is replaced (its raw copy is kept, but its rows are not loaded again),
unless the same content is still current at another path. A file that is gone from the source keeps
its last version: a deleted file does not mean its records never happened.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import duckdb

from engine.core.landing import SourceChangedDuringCopy, land
from engine.core.scan import scan


@dataclass
class IngestSummary:
    run_id: str
    business_id: str
    new: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    duplicate: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)
    unstable: list[str] = field(default_factory=list)

    @property
    def seen(self) -> int:
        return (
            len(self.new) + len(self.changed) + len(self.duplicate) + len(self.unchanged) + len(self.unstable)
        )

    @property
    def taken_in(self) -> int:
        return len(self.new) + len(self.changed)


def new_run_id() -> str:
    return f"{datetime.now():%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:8]}"


def replaced_versions(con: duckdb.DuckDBPyConnection, business_id: str) -> dict[str, str]:
    """Fingerprints whose content was replaced by a newer version at every path they were seen at,
    mapped to the path that holds the newer version."""
    rows = con.execute(
        """
        SELECT m.rel_path, m.sha256, coalesce(r.started_at, TIMESTAMP '1970-01-01'), m.last_seen_run
        FROM ops.file_manifest m LEFT JOIN ops.run_log r ON r.run_id = m.last_seen_run
        WHERE m.business_id = ?
        """,
        [business_id],
    ).fetchall()
    latest: dict[str, tuple] = {}
    for path, sha, started, run in rows:
        if path not in latest or (started, run) > latest[path][1:]:
            latest[path] = (sha, started, run)
    current = {v[0] for v in latest.values()}
    return {sha: path for path, sha, _, _ in sorted(rows) if sha not in current}


def ingest(
    con: duckdb.DuckDBPyConnection,
    business_id: str,
    source_root: Path,
    landing_root: Path,
    run_id: str | None = None,
) -> IngestSummary:
    run_id = run_id or new_run_id()
    started = datetime.now()
    summary = IngestSummary(run_id, business_id)
    con.execute(
        "INSERT INTO ops.run_log (run_id, business_id, stage, started_at, status) VALUES (?, ?, ?, ?, ?)",
        [run_id, business_id, "ingest", started, "running"],
    )
    try:
        result = scan(source_root)
        summary.ignored = result.ignored
        known = con.execute(
            "SELECT rel_path, sha256 FROM ops.file_manifest WHERE business_id = ?", [business_id]
        ).fetchall()
        known_pairs = set(known)
        known_paths = {p for p, _ in known}
        known_hashes = {h for _, h in known}
        landed_hashes = set(known_hashes)
        rows = []
        for f in result.files:
            if (f.rel_path, f.sha256) in known_pairs:
                summary.unchanged.append(f.rel_path)
                con.execute(
                    "UPDATE ops.file_manifest SET last_seen_run = ? "
                    "WHERE business_id = ? AND rel_path = ? AND sha256 = ?",
                    [run_id, business_id, f.rel_path, f.sha256],
                )
                continue
            if f.sha256 in landed_hashes:
                status = "duplicate"
            elif f.rel_path in known_paths:
                status = "changed"
            else:
                status = "new"
            try:
                dest = land(f.abs_path, f.sha256, landing_root, business_id)
            except SourceChangedDuringCopy:
                summary.unstable.append(f.rel_path)
                continue
            landed_hashes.add(f.sha256)
            getattr(summary, status).append(f.rel_path)
            rows.append(
                [business_id, f.rel_path, f.sha256, f.size_bytes, f.mtime, str(dest), status, run_id, run_id]
            )
        if rows:
            con.executemany("INSERT INTO ops.file_manifest VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        current_paths = {f.rel_path for f in result.files}
        summary.missing = sorted(known_paths - current_paths)
        status = "success" if not summary.unstable else "partial"
        message = (
            f"{len(summary.unstable)} file(s) changed during copy; rerun to pick them up"
            if summary.unstable
            else None
        )
    except Exception as exc:
        con.execute(
            "UPDATE ops.run_log SET finished_at = ?, status = 'failed', message = ? WHERE run_id = ?",
            [datetime.now(), repr(exc), run_id],
        )
        raise
    con.execute(
        "UPDATE ops.run_log SET finished_at = ?, status = ?, files_seen = ?, files_new = ?, "
        "files_changed = ?, files_unchanged = ?, files_duplicate = ?, "
        "files_missing = ?, files_ignored = ?, message = ? "
        "WHERE run_id = ?",
        [
            datetime.now(),
            status,
            summary.seen,
            len(summary.new),
            len(summary.changed),
            len(summary.unchanged),
            len(summary.duplicate),
            len(summary.missing),
            len(summary.ignored),
            message,
            run_id,
        ],
    )
    return summary
