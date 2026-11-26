from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer

from engine.config import get_paths
from engine.core.bronze import extract
from engine.core.ingest import ingest
from engine.core.profile import apply_review_file
from engine.core.registry import load_businesses, select_businesses
from engine.core.silver import build_silver
from engine.core.validate import ReconciliationError, validate
from engine.core.warehouse import connect

app = typer.Typer(help="U-Spire data engine", no_args_is_help=True, add_completion=False)


@app.command()
def generate(
    seed: int = 42, profile: Annotated[str, typer.Option(help="dev, benchmark or all")] = "all"
) -> None:
    """Create the made-up messy business folders and their answer keys."""
    from generator.build import generate as gen

    paths = get_paths()
    profiles = ["dev", "benchmark"] if profile == "all" else [profile]
    for p in profiles:
        for m in gen(seed, p, paths.sources, paths.answer_keys):
            rc = m["row_counts"]
            typer.echo(
                f"{m['business_id']:<20} {len(m['files']):>3} files  "
                f"{rc.get('data', 0):>6} data rows  {rc.get('broken', 0):>4} broken  "
                f"{rc.get('skip', 0):>4} skip"
            )
    typer.echo(f"Sources:     {paths.sources}")
    typer.echo(f"Answer keys: {paths.answer_keys}")


@app.command(name="ingest")
def ingest_cmd(business: Annotated[list[str] | None, typer.Option("--business", "-b")] = None) -> None:
    """Pull new or changed files from each business folder into landing (read-only on the source)."""
    paths = get_paths()
    businesses = load_businesses(paths)
    selected = [b for b in select_businesses(businesses, business) if businesses[b].source.is_dir()]
    con = connect(paths.warehouse_file)
    try:
        for bid in selected:
            s = ingest(con, bid, businesses[bid].source, paths.landing)
            typer.echo(
                f"{bid:<20} seen {s.seen:>3}  new {len(s.new):>3}  changed {len(s.changed):>3}  "
                f"duplicate {len(s.duplicate):>3}  unchanged {len(s.unchanged):>3}  "
                f"missing {len(s.missing):>3}  ignored {len(s.ignored):>3}  run {s.run_id}"
            )
    finally:
        con.close()


@app.command()
def bronze(business: Annotated[list[str] | None, typer.Option("--business", "-b")] = None) -> None:
    """Read landed files into raw text rows with lineage (bronze)."""
    paths = get_paths()
    con = connect(paths.warehouse_file)
    try:
        for bid in select_businesses(load_businesses(paths), business):
            s = extract(con, bid)
            typer.echo(
                f"{bid:<20} read {len(s.read):>3}  already {len(s.already_read):>3}  "
                f"unsupported {len(s.unsupported):>3}  failed {len(s.failed):>3}  "
                f"rows {s.rows:>7}  run {s.run_id}"
            )
            for rel, err in s.failed.items():
                typer.echo(f"  FAILED {rel}: {err}")
            for rel, sheet, reason in s.needs_review:
                typer.echo(f"  HEADER NEEDS REVIEW {rel} [{sheet}]: {reason}")
    finally:
        con.close()


@app.command()
def silver(business: Annotated[list[str] | None, typer.Option("--business", "-b")] = None) -> None:
    """Map columns to standard fields and clean values (silver). Unsure decisions go to the review file."""
    paths = get_paths()
    businesses = load_businesses(paths)
    con = connect(paths.warehouse_file)
    try:
        for bid in select_businesses(businesses, business):
            s = build_silver(con, bid, businesses[bid].domain, review_dir=paths.review)
            rows = "  ".join(f"{t} {n:>6}" for t, n in s.rows.items())
            typer.echo(
                f"{bid:<20} sheets mapped {s.sheets_applied:>3}  waiting {s.sheets_review:>3}  "
                f"header unsure {s.sheets_header_review:>3}  {rows}  run {s.run_id}"
            )
            if s.review_items:
                typer.echo(f"  {s.review_items} decisions wait for review: {s.review_file}")
    finally:
        con.close()


@app.command()
def review(business: Annotated[list[str], typer.Option("--business", "-b")]) -> None:
    """Save the answers typed into a business's review file, then rebuild its silver tables."""
    paths = get_paths()
    businesses = load_businesses(paths)
    con = connect(paths.warehouse_file)
    try:
        for bid in select_businesses(businesses, business):
            path = paths.review / bid / "mapping_review.csv"
            if not path.exists():
                typer.echo(f"{bid:<20} no review file at {path}")
                continue
            problems: list[str] = []
            saved = apply_review_file(con, bid, path, businesses[bid].domain, problems=problems)
            typer.echo(f"{bid:<20} saved {saved} confirmed decisions")
            for p in problems:
                typer.echo(f"  NOT SAVED {p}")
    finally:
        con.close()
    silver(business)
    validate_cmd(business)


@app.command(name="validate")
def validate_cmd(business: Annotated[list[str] | None, typer.Option("--business", "-b")] = None) -> None:
    """Check every silver row, flag what fails with the reason, and prove every row is accounted for."""
    paths = get_paths()
    businesses = load_businesses(paths)
    con = connect(paths.warehouse_file)
    try:
        for bid in select_businesses(businesses, business):
            try:
                s = validate(con, bid, businesses[bid].domain, review_dir=paths.review)
            except ReconciliationError as exc:
                typer.echo(f"{bid:<20} RUN FAILED, rows do not balance: {exc}")
                raise typer.Exit(1) from exc
            typer.echo(
                f"{bid:<20} {s.files:>3} files balanced  read {s.rows_read:>7} = loaded {s.loaded:>7} "
                f"+ flagged {s.flagged:>5} + skipped {s.skipped:>5}  run {s.run_id}"
            )
            for note in s.notes:
                typer.echo(f"  NOTE {note}")
            if s.flagged:
                top = ", ".join(f"{c} {n}" for c, n in s.flag_reasons.most_common())
                typer.echo(f"  flagged rows wait for review ({top}): {s.review_file}")
    finally:
        con.close()


@app.command()
def run(business: Annotated[list[str] | None, typer.Option("--business", "-b")] = None) -> None:
    """Run the whole pipeline. Stages are added phase by phase."""
    ingest_cmd(business)
    bronze(business)
    silver(business)
    validate_cmd(business)


@app.command()
def score(business: Annotated[list[str] | None, typer.Option("--business", "-b")] = None) -> None:
    """Score product matching against the answer keys (precision, recall, merges, splits)."""
    from engine.score import score_products

    paths = get_paths()
    con = connect(paths.warehouse_file)
    try:
        for bid in select_businesses(load_businesses(paths), business):
            if not (paths.answer_keys / bid / "row_truth.csv").exists():
                typer.echo(f"{bid:<20} no answer key")
                continue
            typer.echo(score_products(con, bid, paths.answer_keys).report())
    finally:
        con.close()


@app.command(name="add-business")
def add_business(
    business_id: Annotated[
        str, typer.Option("--id", help="a short id: letters, digits and _ (e.g. mama_shop)")
    ],
    name: Annotated[str, typer.Option(help="the business's name as it should appear on the report")],
    folder: Annotated[str, typer.Option(help="the folder holding its files (a folder inside sources/inbox)")],
    kind: Annotated[str, typer.Option("--type", help="shop or pharmacy")] = "shop",
) -> None:
    """Register a business whose files are in a folder, so `engine run -b <id>` and Airflow can read them."""
    import re

    from engine.core.registry import REGISTRY_FILE

    paths = get_paths()
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", business_id):
        raise typer.BadParameter(
            "use lower-case letters, digits and _ only, starting with a letter", param_hint="--id"
        )
    if kind not in ("shop", "pharmacy"):
        raise typer.BadParameter("shop or pharmacy", param_hint="--type")
    if business_id in load_businesses(paths):
        raise typer.BadParameter(f"{business_id} is already registered", param_hint="--id")
    src = Path(folder)
    if not src.is_absolute():
        src = paths.sources / "inbox" / folder
    if not src.is_dir():
        raise typer.BadParameter(f"{src} is not a folder", param_hint="--folder")
    try:
        source = src.resolve().relative_to(paths.sources.resolve()).as_posix()
    except ValueError:
        source = str(src.resolve())
        typer.echo("Note: this folder is outside sources/inbox, so Airflow in Docker cannot see it.")
    entry = (
        f"  - business_id: {business_id}\n    name: {json.dumps(name)}\n    type: {kind}\n"
        f"    domain: inventory\n    source: {json.dumps(source)}\n"
    )
    text = REGISTRY_FILE.read_text(encoding="utf-8")
    REGISTRY_FILE.write_text(text.rstrip("\n") + "\n" + entry, encoding="utf-8", newline="\n")
    typer.echo(f"Registered {business_id} ({name}) reading {src}")
    typer.echo(f"Next: python -m uv run engine run -b {business_id}")


@app.command()
def benchmark(
    business: Annotated[list[str] | None, typer.Option("--business", "-b")] = None,
    out: Annotated[str | None, typer.Option(help="where to write the results as JSON")] = None,
) -> None:
    """Score every physical row against the answer key: recovered, to a person, wrong (default: held-out)."""
    import subprocess
    from datetime import UTC, datetime

    import duckdb

    from engine.benchmark import score_benchmark, write_results
    from engine.config import PROJECT_ROOT
    from engine.gold_check import check_gold
    from engine.score import score_products

    paths = get_paths()
    businesses = load_businesses(paths)
    ids = (
        select_businesses(businesses, business)
        if business
        else [b for b in businesses if businesses[b].held_out]
    )
    con = duckdb.connect(str(paths.warehouse_file), read_only=True)
    scores, products, golds = [], {}, {}
    try:
        for bid in ids:
            if not (paths.answer_keys / bid / "row_truth.csv").exists():
                typer.echo(f"{bid:<20} no answer key")
                continue
            sc = score_benchmark(con, bid, paths.answer_keys)
            ps = score_products(con, bid, paths.answer_keys)
            typer.echo(sc.report())
            typer.echo(ps.report())
            scores.append(sc)
            products[bid] = {
                k: str(getattr(ps, k))
                for k in (
                    "rows",
                    "rows_matched",
                    "rows_review",
                    "rows_unlisted",
                    "row_precision",
                    "row_recall",
                    "spelling_precision",
                    "spelling_recall",
                    "pair_precision",
                    "pair_recall",
                )
            } | {"merges": ps.merges, "splits": ps.splits}
            has_gold = con.execute(
                "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'gold'"
            ).fetchone()[0]
            if has_gold:
                g = check_gold(con, bid, paths.answer_keys)
                typer.echo(g.report())
                golds[bid] = {
                    c.name: {"key": c.expected, "gold": c.got, "differences": len(c.differences)}
                    for c in g.checks
                }
    finally:
        con.close()
    commit = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], cwd=PROJECT_ROOT, capture_output=True, text=True
    ).stdout.strip()
    total = {k: sum(getattr(s, k) for s in scores) for k in ("records", "recovered", "to_person", "wrong")}
    typer.echo(
        f"ALL: {total['records']:,} real records, recovered {total['recovered']:,}, "
        f"to a person {total['to_person']:,}, wrong rows {total['wrong']:,}"
    )
    if out:
        write_results(
            scores,
            {
                "scored_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "engine_commit": commit,
                "total": total,
                "products": products,
                "gold": golds,
            },
            Path(out),
        )
        typer.echo(f"Results: {out}")


@app.command()
def gold(
    business: Annotated[list[str] | None, typer.Option("--business", "-b")] = None,
    check: Annotated[
        bool, typer.Option("--check/--no-check", help="compare gold with the answer keys")
    ] = True,
    target: Annotated[str, typer.Option(help="local (DuckDB) or bigquery")] = "local",
) -> None:
    """Build gold (dbt build) for the named businesses, then check it against the answer keys."""
    from engine.gold import build_gold
    from engine.gold_check import check_gold

    paths = get_paths()
    ids = select_businesses(load_businesses(paths), business)
    if not build_gold(ids, target):
        raise typer.Exit(1)
    if not check or target != "local":
        return
    con = connect(paths.warehouse_file)
    try:
        failed = False
        for bid in ids:
            if not (paths.answer_keys / bid / "row_truth.csv").exists():
                typer.echo(f"{bid:<20} no answer key")
                continue
            result = check_gold(con, bid, paths.answer_keys)
            typer.echo(result.report())
            failed |= not result.ok
    finally:
        con.close()
    if failed:
        raise typer.Exit(1)


@app.command()
def report(business: Annotated[list[str] | None, typer.Option("--business", "-b")] = None) -> None:
    """Write the Excel report for each business from the gold tables (run `engine gold` first)."""
    import duckdb

    from engine.core.report import ReportError, build_report
    from engine.domains import get_pack

    paths = get_paths()
    businesses = load_businesses(paths)
    con = duckdb.connect(str(paths.warehouse_file), read_only=True)
    failed = False
    try:
        for bid in select_businesses(businesses, business):
            b = businesses[bid]
            try:
                typer.echo(f"{bid:<20} {build_report(con, b, get_pack(b.domain), paths.output)}")
            except ReportError as exc:
                typer.echo(f"{bid:<20} NO REPORT: {exc}")
                failed = True
    finally:
        con.close()
    if failed:
        raise typer.Exit(1)


@app.command()
def status() -> None:
    """Show recent runs and what is in the manifest."""
    paths = get_paths()
    con = connect(paths.warehouse_file)
    try:
        for row in con.execute(
            "SELECT business_id, status, count(*) FROM ops.file_manifest GROUP BY ALL ORDER BY ALL"
        ).fetchall():
            typer.echo(f"manifest  {row[0]:<20} {row[1]:<10} {row[2]}")
        for row in con.execute(
            "SELECT run_id, business_id, stage, status, files_seen, files_new, files_changed "
            "FROM ops.run_log ORDER BY started_at DESC LIMIT 10"
        ).fetchall():
            typer.echo(
                f"run       {row[0]}  {row[1]:<20} {row[2]:<7} {row[3]:<8} "
                f"seen {row[4]} new {row[5]} changed {row[6]}"
            )
    finally:
        con.close()


cloud = typer.Typer(help="Raw files and review answers in Supabase Storage", no_args_is_help=True)
app.add_typer(cloud, name="cloud")

BusinessOption = Annotated[list[str] | None, typer.Option("--business", "-b")]


@cloud.command(name="push-raw")
def cloud_push_raw(business: BusinessOption = None) -> None:
    """Copy each business's folder up to the bucket (the folder is only read; nothing is overwritten)."""
    from engine.core.cloud import CloudError, Storage, push_raw

    businesses = load_businesses(get_paths())
    try:
        store = Storage.from_env()
        for bid in select_businesses(businesses, business):
            r = push_raw(store, bid, businesses[bid].source)
            typer.echo(
                f"{bid:<20} files {r.files:>3}  uploaded {r.uploaded:>3}  "
                f"already there {r.already_there:>3}  ignored {r.ignored:>3}"
            )
    except CloudError as exc:
        typer.echo(f"CLOUD ERROR {exc}")
        raise typer.Exit(1) from exc


@cloud.command(name="pull-raw")
def cloud_pull_raw(business: BusinessOption = None) -> None:
    """Restore each business's files from the bucket into its folder; a different file is left alone."""
    from engine.core.cloud import CloudError, Storage, pull_raw

    businesses = load_businesses(get_paths())
    failed = False
    try:
        store = Storage.from_env()
        for bid in select_businesses(businesses, business):
            r = pull_raw(store, bid, businesses[bid].source)
            typer.echo(
                f"{bid:<20} files {r.files:>3}  written {r.written:>3}  already there {r.already_there:>3}  "
                f"conflicts {len(r.conflicts):>3}"
            )
            for rel in r.conflicts:
                typer.echo(f"  CONFLICT {rel}: a different file is already in the folder; left alone")
            failed |= bool(r.conflicts)
    except CloudError as exc:
        typer.echo(f"CLOUD ERROR {exc}")
        raise typer.Exit(1) from exc
    if failed:
        raise typer.Exit(1)


@cloud.command(name="publish")
def cloud_publish(business: BusinessOption = None) -> None:
    """Load the clean tables into BigQuery (replacing what they held) for `gold --target bigquery`."""
    from engine.core.bigquery import publish
    from engine.core.cloud import CloudError
    from engine.domains import get_pack

    paths = get_paths()
    businesses = load_businesses(paths)
    ids = select_businesses(businesses, business)
    con = connect(paths.warehouse_file)
    try:
        for domain in sorted({businesses[b].domain for b in ids}):
            same = [b for b in ids if businesses[b].domain == domain]
            for table, rows in publish(con, same, get_pack(domain).PUBLISH_TABLES).items():
                typer.echo(f"{domain:<12} {table:<24} {rows:>7} rows loaded")
    except CloudError as exc:
        typer.echo(f"CLOUD ERROR {exc}")
        raise typer.Exit(1) from exc
    finally:
        con.close()


@cloud.command(name="parity")
def cloud_parity(business: BusinessOption = None) -> None:
    """Check that every gold table in BigQuery holds exactly the rows the DuckDB gold holds."""
    from engine.core.bigquery import check_parity
    from engine.core.cloud import CloudError
    from engine.domains import get_pack

    paths = get_paths()
    businesses = load_businesses(paths)
    ids = select_businesses(businesses, business)
    con = connect(paths.warehouse_file)
    failed = False
    try:
        for domain in sorted({businesses[b].domain for b in ids}):
            same = [b for b in ids if businesses[b].domain == domain]
            typer.echo(f"{domain}: {', '.join(same)}")
            for result in check_parity(con, same, get_pack(domain).GOLD_TABLES):
                typer.echo(result.report())
                failed |= not result.ok
    except CloudError as exc:
        typer.echo(f"CLOUD ERROR {exc}")
        raise typer.Exit(1) from exc
    finally:
        con.close()
    if failed:
        typer.echo("PARITY FAILED: BigQuery gold is not the same as DuckDB gold")
        raise typer.Exit(1)
    typer.echo("PARITY OK: BigQuery gold equals DuckDB gold")


@cloud.command(name="save-state")
def cloud_save_state(business: BusinessOption = None) -> None:
    """Save the confirmed review answers to the bucket."""
    from engine.core.cloud import CloudError, Storage, save_state

    paths = get_paths()
    con = connect(paths.warehouse_file)
    try:
        store = Storage.from_env()
        for bid in select_businesses(load_businesses(paths), business):
            typer.echo(f"{bid:<20} saved {save_state(store, con, bid)} confirmed answers")
    except CloudError as exc:
        typer.echo(f"CLOUD ERROR {exc}")
        raise typer.Exit(1) from exc
    finally:
        con.close()


@cloud.command(name="load-state")
def cloud_load_state(business: BusinessOption = None) -> None:
    """Restore saved review answers into the warehouse (answers already there win)."""
    from engine.core.cloud import CloudError, Storage, load_state

    paths = get_paths()
    con = connect(paths.warehouse_file)
    try:
        store = Storage.from_env()
        for bid in select_businesses(load_businesses(paths), business):
            typer.echo(f"{bid:<20} restored {load_state(store, con, bid)} confirmed answers")
    except CloudError as exc:
        typer.echo(f"CLOUD ERROR {exc}")
        raise typer.Exit(1) from exc
    finally:
        con.close()


if __name__ == "__main__":
    app()
