"""BigQuery copy of the warehouse: load the clean tables up, then check gold against the DuckDB gold.

The sandbox has no DML, so tables are loaded whole (WRITE_TRUNCATE) and dbt builds gold with
CREATE OR REPLACE. A load therefore replaces what a table held: publish the same set of businesses
that gold is built for (the default is every business that is not held out).
"""

from __future__ import annotations

import math
import os
import re
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import duckdb

from engine.core.cloud import CloudError, load_dotenv


def _id_list(business_ids: list[str]) -> str:
    bad = [b for b in business_ids if not re.fullmatch(r"[a-z0-9_]+", b)]
    if bad:
        raise CloudError(f"Not a business id: {bad}")
    return ", ".join(f"'{b}'" for b in business_ids)


def settings() -> tuple[str, str, str, str]:
    load_dotenv()
    project = os.environ.get("GCP_PROJECT")
    if not project:
        raise CloudError("GCP_PROJECT must be set (in .env or the environment).")
    return (
        project,
        os.environ.get("BQ_LOCATION", "US"),
        os.environ.get("BQ_CLEAN_DATASET", "uspire_clean"),
        os.environ.get("BQ_GOLD_DATASET", "uspire_gold"),
    )


def client():
    from google.cloud import bigquery

    project, location, _, _ = settings()
    return bigquery.Client(project=project, location=location)


def _plain_columns(con: duckdb.DuckDBPyConnection, schema: str, table: str) -> list[str]:
    """Columns BigQuery can take as they are: lists (the issue codes) are left behind."""
    rows = con.execute(f"DESCRIBE {schema}.{table}").fetchall()
    return [name for name, typ, *_ in rows if "[" not in typ and "STRUCT" not in typ]


def publish(
    con: duckdb.DuckDBPyConnection, business_ids: list[str], tables: tuple[tuple[str, str], ...]
) -> dict[str, int]:
    """Load each table's rows for these businesses into the clean dataset. Returns rows loaded per table."""
    from google.cloud import bigquery

    bq = client()
    project, location, dataset, _ = settings()
    bq.create_dataset(bigquery.Dataset(f"{project}.{dataset}"), exists_ok=True)
    ids = _id_list(business_ids)
    loaded: dict[str, int] = {}
    with tempfile.TemporaryDirectory() as tmp:
        for schema, table in tables:
            cols = ", ".join(f'"{c}"' for c in _plain_columns(con, schema, table))
            parquet = Path(tmp) / f"{table}.parquet"
            con.execute(
                f"COPY (SELECT {cols} FROM {schema}.{table} WHERE business_id IN ({ids})) "
                f"TO '{parquet.as_posix()}' (FORMAT parquet)"
            )
            config = bigquery.LoadJobConfig(
                source_format=bigquery.SourceFormat.PARQUET,
                write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
            )
            with parquet.open("rb") as fh:
                job = bq.load_table_from_file(fh, f"{project}.{dataset}.{table}", job_config=config)
                job.result()
            loaded[f"{schema}.{table}"] = job.output_rows
    return loaded


@dataclass
class TableParity:
    table: str
    duck_rows: int
    bq_rows: int
    only_duckdb: list = field(default_factory=list)
    only_bigquery: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.duck_rows == self.bq_rows and not self.only_duckdb and not self.only_bigquery

    def report(self) -> str:
        if self.ok:
            return f"  ok   {self.table:<20} {self.duck_rows:>7} rows identical"
        lines = [f"  DIFF {self.table:<20} duckdb {self.duck_rows} rows, bigquery {self.bq_rows} rows"]
        lines += [f"         only in duckdb:   {r}" for r in self.only_duckdb[:3]]
        lines += [f"         only in bigquery: {r}" for r in self.only_bigquery[:3]]
        return "\n".join(lines)


def _norm(value):
    if isinstance(value, float):
        return None if math.isnan(value) else round(value, 6) + 0.0
    if isinstance(value, (list, tuple)):
        return tuple(sorted(_norm(v) for v in value))
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


def check_parity(
    con: duckdb.DuckDBPyConnection, business_ids: list[str], gold_tables: tuple[str, ...]
) -> list[TableParity]:
    """Every gold table in BigQuery must hold exactly the rows the DuckDB gold holds."""
    bq = client()
    project, _, _, gold = settings()
    ids = _id_list(business_ids)
    out = []
    for table in gold_tables:
        cols = [r[0] for r in con.execute(f"DESCRIBE gold.{table}").fetchall()]
        names = ", ".join(f"`{c}`" for c in cols)
        duck = con.execute(
            f"SELECT {', '.join(chr(34) + c + chr(34) for c in cols)} FROM gold.{table} "
            f"WHERE business_id IN ({ids})"
        ).fetchall()
        sql = f"SELECT {names} FROM `{project}.{gold}.{table}` WHERE business_id IN ({ids})"
        remote = [tuple(row.values()) for row in bq.query(sql).result()]
        a = Counter(tuple(_norm(v) for v in row) for row in duck)
        b = Counter(tuple(_norm(v) for v in row) for row in remote)
        out.append(
            TableParity(table, len(duck), len(remote), list((a - b).elements()), list((b - a).elements()))
        )
    return out
