"""Gold stage: run the dbt project in `dbt/` against the DuckDB warehouse.

dbt reads the `clean.*` tables and `silver.product`, and writes the `gold` schema. The businesses are passed
as a dbt var, so gold is only ever built for the businesses named (held-out ones only when asked for).
"""

from __future__ import annotations

import json
import os

from dbt.cli.main import dbtRunner

from engine.config import PROJECT_ROOT, get_paths
from engine.core.cloud import load_dotenv

DBT_DIR = PROJECT_ROOT / "dbt"


def build_gold(business_ids: list[str], target: str = "local") -> bool:
    """dbt build for these businesses on a target (local DuckDB or bigquery). True when everything passed."""
    os.environ.setdefault("USPIRE_DATA_DIR", str(get_paths().root))
    if target == "bigquery":
        load_dotenv()
    args = [
        "build",
        "--target",
        target,
        "--project-dir",
        str(DBT_DIR),
        "--profiles-dir",
        str(DBT_DIR),
        "--vars",
        json.dumps({"business_ids": business_ids}),
    ]
    return dbtRunner().invoke(args).success
