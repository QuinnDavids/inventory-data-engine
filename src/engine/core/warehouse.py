"""DuckDB warehouse connection and the engine's own bookkeeping tables (schema `ops`).

DuckDB allows one writer at a time, so pipeline stages run one after another.
"""

from __future__ import annotations

from pathlib import Path

import duckdb

OPS_DDL = """
CREATE SCHEMA IF NOT EXISTS ops;

CREATE TABLE IF NOT EXISTS ops.run_log (
    run_id           VARCHAR PRIMARY KEY,
    business_id      VARCHAR NOT NULL,
    stage            VARCHAR NOT NULL,
    started_at       TIMESTAMP NOT NULL,
    finished_at      TIMESTAMP,
    status           VARCHAR NOT NULL,
    files_seen       INTEGER,
    files_new        INTEGER,
    files_changed    INTEGER,
    files_unchanged  INTEGER,
    files_duplicate  INTEGER,
    files_missing    INTEGER,
    files_ignored    INTEGER,
    message          VARCHAR
);

CREATE TABLE IF NOT EXISTS ops.file_manifest (
    business_id      VARCHAR NOT NULL,
    rel_path         VARCHAR NOT NULL,
    sha256           VARCHAR NOT NULL,
    size_bytes       BIGINT NOT NULL,
    source_mtime     TIMESTAMP NOT NULL,
    landing_path     VARCHAR NOT NULL,
    status           VARCHAR NOT NULL,
    first_seen_run   VARCHAR NOT NULL,
    last_seen_run    VARCHAR NOT NULL,
    PRIMARY KEY (business_id, rel_path, sha256)
);
"""

BRONZE_DDL = """
CREATE SCHEMA IF NOT EXISTS bronze;

CREATE TABLE IF NOT EXISTS bronze.file_read (
    business_id      VARCHAR NOT NULL,
    source_file_hash VARCHAR NOT NULL,
    rel_path         VARCHAR NOT NULL,
    format           VARCHAR,
    status           VARCHAR NOT NULL,
    reader_version   VARCHAR NOT NULL,
    encoding         VARCHAR,
    delimiter        VARCHAR,
    sheets           INTEGER,
    rows_read        INTEGER,
    error            VARCHAR,
    run_id           VARCHAR NOT NULL,
    PRIMARY KEY (business_id, source_file_hash)
);

CREATE TABLE IF NOT EXISTS bronze.raw_rows (
    business_id      VARCHAR NOT NULL,
    source_file_hash VARCHAR NOT NULL,
    sheet            VARCHAR NOT NULL,
    source_row       INTEGER NOT NULL,
    cells            VARCHAR[] NOT NULL,
    run_id           VARCHAR NOT NULL,
    PRIMARY KEY (business_id, source_file_hash, sheet, source_row)
);

CREATE TABLE IF NOT EXISTS bronze.sheet_layout (
    business_id      VARCHAR NOT NULL,
    source_file_hash VARCHAR NOT NULL,
    sheet            VARCHAR NOT NULL,
    status           VARCHAR NOT NULL,
    header_row       INTEGER,
    header_cells     VARCHAR[],
    data_start_row   INTEGER,
    confidence       DOUBLE NOT NULL,
    runner_up_row    INTEGER,
    runner_up_score  DOUBLE,
    reason           VARCHAR,
    run_id           VARCHAR NOT NULL,
    PRIMARY KEY (business_id, source_file_hash, sheet)
);
"""


def connect(path: Path) -> duckdb.DuckDBPyConnection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(path))
    con.execute(OPS_DDL)
    con.execute(BRONZE_DDL)
    return con
