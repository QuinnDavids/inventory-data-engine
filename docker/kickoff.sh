#!/bin/bash
set -euo pipefail

DAG=uspire_inventory
echo "Waiting for Airflow to load $DAG ..."
for _ in $(seq 1 60); do
  if airflow dags list --output plain 2>/dev/null | grep -q "^$DAG"; then
    break
  fi
  sleep 5
done
airflow dags list --output plain 2>/dev/null | grep -q "^$DAG" || { echo "$DAG never appeared"; exit 1; }

if [ -n "$(airflow dags list-import-errors --output plain 2>/dev/null | grep -v '^$' | tail -n +2)" ]; then
  airflow dags list-import-errors
  exit 1
fi

airflow dags unpause "$DAG"
airflow dags trigger "$DAG"
echo "Started a run of $DAG. Watch it at http://localhost:8080 (login airflow / airflow)."
