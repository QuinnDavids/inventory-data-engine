FROM apache/airflow:3.3.2-python3.12

USER root
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv
RUN mkdir -p /opt/engine /opt/engine-venv /data \
    && chown -R airflow:0 /opt/engine /opt/engine-venv /data

USER airflow
WORKDIR /opt/engine
ENV UV_PROJECT_ENVIRONMENT=/opt/engine-venv \
    UV_PYTHON=/usr/python/bin/python3.12 \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    UE_ENGINE_BIN=/opt/engine-venv/bin/engine \
    USPIRE_DATA_DIR=/data

COPY --chown=airflow:0 pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project

COPY --chown=airflow:0 src ./src
COPY --chown=airflow:0 dbt ./dbt
COPY --chown=airflow:0 config ./config
RUN uv sync --frozen --no-dev
