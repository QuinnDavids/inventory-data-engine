"""Daily run of the inventory pipeline: one task per stage, in order."""

from __future__ import annotations

from datetime import timedelta

import pendulum
from airflow.sdk import DAG, Param, get_current_context, task
from uspire_orchestration import STAGES, alert_on_failure, check_businesses, run_stage


def _stage_task(stage):
    @task(task_id=stage.name, retries=stage.retries)
    def run():
        businesses = get_current_context()["params"]["businesses"]
        run_stage(stage.name, check_businesses(businesses))

    return run()


with DAG(
    dag_id="uspire_inventory",
    description="ingest, bronze, silver, validate, gold, report",
    schedule="0 6 * * *",
    start_date=pendulum.datetime(2026, 1, 1, tz="Africa/Lagos"),
    catchup=False,
    max_active_runs=1,
    params={
        "businesses": Param(
            [],
            type="array",
            items={"type": "string", "pattern": "^[a-z0-9_]+$"},
            description="Business ids (config/businesses.yaml). Empty = every business not held out.",
        )
    },
    default_args={
        "retry_delay": timedelta(minutes=2),
        "execution_timeout": timedelta(hours=1),
        "on_failure_callback": alert_on_failure,
    },
    tags=["uspire", "inventory"],
):
    previous = None
    for stage in STAGES:
        current = _stage_task(stage)
        if previous is not None:
            previous >> current
        previous = current
