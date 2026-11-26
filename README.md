# Inventory Data Engine

**On a held-out test business the engine had never seen, it recovered 30,646 of 30,650 records (99.99%) with every value right, lost none, and caught all 293 planted bad rows.** The engine was frozen before the test data was written, and the test was scored once.

The engine pulls a business's stock records out of a folder of messy files (Excel, CSV, Word, PDF, POS exports) without ever changing the originals. It loads them into a clean warehouse, returns an Excel stock report, and proves that no record was lost on the way.

It was built for the main thing that stops small Nigerian shops and pharmacies from switching to a new system: the fear of losing their records. So the core feature is not a dashboard. It is a reconciliation that shows every row of every file and where it ended up.

## Results

Two made-up businesses, a provisions shop and a pharmacy, each with two years of history written out as messy files in 6 formats. The answer key holds the true value of every row. Every physical row is scored:

- **Recovered:** loaded with every value equal to the key (product, batch, date, type, quantity, cost, price).
- **Wrong:** loaded with any value different, or left out.
- **Waiting for a person:** neither right nor wrong. It costs the owner time, so it is shown separately.
- **Planted bad rows** (an unknown item, an impossible date, a blank quantity) must be sent to review, never loaded and never dropped.

| Final benchmark: 30,650 real records | Nobody answers anything | After the owner answers the engine's questions |
| --- | --- | --- |
| Recovered with every value right | 10,572 (34.5%) | **30,646 (99.99%)** |
| Waiting for a person | 20,077 | 0 |
| Wrong | **1** | **4 (0.013%)** |
| Planted bad rows caught | 293 of 293 | 293 of 293, all with the true reason |
| Records lost | 0 | 0 |

On files it has never seen, the engine loads only what it is sure of and asks about the rest. The owner's part was two rounds of questions in a spreadsheet: what each column of 40 new layouts means, plus 13 questions about units, box sizes and one product code. Nothing it was unsure of loaded until the owner answered. The 4 wrong rows come from one odd product spelling, which put half of a strength in front of the name.

### How the number was earned (three rounds, all published)

The first honest score was worse, and it is kept. Each round fixed **general** weaknesses, never the particular test files. Each fix was then re-tested on a **new** held-out set, because a test set that has been looked at is no longer blind.

| | Round 1 | Round 2 | Round 3 (final) |
| --- | --- | --- | --- |
| Recovered after answers | 72.5% | 98.3% | **99.99%** |
| Wrong after answers | 1.05% | 1.64% | **0.013%** |
| Wrong with nobody answering | 0.01% | 2.3% | **0.003%** |
| Records lost | 0 | 0 | 0 |
| What the round taught | Names written with the size first ("400g Peak Milk") split products; a guess about an unfamiliar heading can be confidently wrong | Judge a column by its values, not only its heading; no product guessing before the price list is read; "400 grams" is 400g | — |

The raw results are in [`results/`](results/). Limits: the same person wrote the engine and the test sets, so this measures behaviour on realistic mess, not on real shops. Sample files from real businesses are the next test.

## How it works

```mermaid
flowchart TD
    A["Business folder<br/>(read-only)"] -->|scan, SHA-256, copy new or changed files| B["Landing<br/>raw copies kept forever"]
    B --> C["Bronze<br/>every cell as text, plus where it came from"]
    C --> D["Silver<br/>columns matched, dates, naira, units and products read,<br/>every decision scored"]
    D -->|below 0.85: ask| R["Review file<br/>the owner answers in Excel;<br/>answers are saved and reused"]
    R --> D
    D --> E["Validate<br/>every row loaded, flagged with a reason,<br/>or skipped on purpose"]
    E -->|rows read = loaded + flagged + skipped,<br/>or the run fails| F["Clean tables"]
    F --> G["Gold (dbt)<br/>stock on hand, value, low stock,<br/>expiry, count gaps"]
    G --> H["Excel report<br/>incl. a Data health sheet"]
```

| Stage | What it does |
| --- | --- |
| Ingest | Walks the business's folder read-only, fingerprints every file (SHA-256), and copies only new or changed files into a write-once landing area. Running twice takes in nothing new. A file saved again replaces its older version |
| Bronze | One reader per format (xlsx, xls, csv, txt, docx, pdf), every value kept as text with its file, sheet and row. Finds the real header row in a messy sheet by its shape (title rows, merged cells, repeated headers), with a confidence score |
| Silver | Matches columns to standard fields (synonyms plus fuzzy matching, then a check that the values fit). Reads day/month order from evidence, naira amounts in their many spellings, and units, inferring carton sizes from price ratios. Matches product names without ever merging different sizes. Every decision carries a confidence; below 0.85 it waits for a person |
| Validate | pandera rules per record type. Every row gets exactly one outcome, and the per-file count must balance or nothing is written |
| Gold | dbt models: stock on hand (last physical count plus movements since), stock value, low stock, items near expiry, and gaps between counted and calculated stock. 88 dbt models and tests |
| Report | An openpyxl workbook in plain English: summary, stock on hand, low stock, close to expiry, count check, movements, rows to check, and data health |

### The trust rules every stage keeps

1. Read-only on the source: the engine never edits, moves or deletes a business's files.
2. The raw copy is kept forever, so any result can be rebuilt from it.
3. Every row is accounted for: rows read = loaded + flagged + skipped on purpose, or the run fails.
4. Flag, never drop: a row the engine can't read with confidence goes to review with a reason.
5. No guessing: every column match, date order, unit conversion and product match is scored; below the threshold a person confirms it, and the answer is reused.
6. Lineage on every row: source file, sheet, row and run.
7. Safe to rerun: the same files twice give the same result.
8. Free to run: open-source tools and free tiers only.

## The whole workflow, local and cloud

**On a laptop.** The `engine` command runs each stage, and Apache Airflow 3 runs the same stages as a daily DAG inside Docker Compose: one task per stage, retries on the stages where a retry can help, and an alert when a stage gives up. Validate and gold never retry: rows that don't balance are a finding, not an accident. A business's own files are dropped into an inbox folder that Airflow can read but never change.

**In the cloud, every day, with nobody touching it:**

1. **Supabase Storage** holds the raw files, stored by fingerprint with a manifest that only grows, plus the answers people have given.
2. **A timer in Supabase** (pg_cron with pg_net, [`scripts/supabase_daily_timer.sql`](scripts/supabase_daily_timer.sql)) starts the daily run at 05:00 Lagos time by calling the GitHub Actions workflow. GitHub's own scheduler never fired on this account (tested with a 5-minute workflow in two repositories), so the timer lives in Supabase. Its GitHub token is kept in Supabase Vault, never in code.
3. **GitHub Actions** runs on a machine that starts empty every day. It pulls the raw files and answers from Supabase, runs the whole engine, and builds gold twice: once in DuckDB, and once in **BigQuery** through a second dbt profile. It checks that every gold table is identical on both, row for row, then saves the Excel reports.

Because the runner starts empty, every daily run proves the warehouse can be rebuilt from the raw files alone. That is also why BigQuery's 60-day table expiry does no harm.

The workflow files are in [`ci/`](ci/) for reading. In the original repository they run as GitHub Actions; here they are reference copies, because this repository leaves out the parts they need (see below).

## Tool stack

Python 3.12 (pandas, openpyxl, rapidfuzz, pdfplumber, python-docx), pandera and pytest, DuckDB, dbt-core with dbt-duckdb and dbt-bigquery, Apache Airflow 3, Docker Compose, Supabase (Storage, pg_cron, Vault), BigQuery, GitHub Actions, and uv for dependencies.

## What is in this repository

| Path | What it is |
| --- | --- |
| `src/engine/core/` | The domain-agnostic engine: scan, landing, ingest, bronze readers, header detection, column matching with value checks, value parsing (dates, naira, numbers), unit factors, product matching, the review file and saved answers, validation and reconciliation, the Excel workbook core, and the cloud steps |
| `src/engine/` | The command line, the accuracy scorer (`benchmark.py`), the product scorer, and the gold check against an answer key |
| `src/generator/` | The messy company generator: simulated history, then messy files in 6 formats plus the answer key. The development mess profile is included |
| `dbt/` | The gold models and tests |
| `dags/`, `docker/`, `Dockerfile`, `compose.yaml` | Airflow and Docker |
| `scripts/` | The Supabase timer and the benchmark runner, which answers the review questions from the answer key only |
| `results/` | Every benchmark result, including the weaker earlier rounds |
| `ci/` | The GitHub Actions workflows, for reading |

## What is not public

These parts are the product's own know-how and stay private. They are **available on request to a hiring party or interviewer**:

- **The inventory domain pack:** the vocabulary (column synonyms, record kinds, unit words), the product-matching rules for inventory, the pandera checks, and the report templates and wording.
- **The held-out benchmark settings:** the mess profiles used for scoring, so the tests stay honest.
- **Client-specific parts**, and the full test suite (354 tests, run on every push in the private repository).

Without the domain pack this repository does not run end to end. It is here to be read.

## Licence

[PolyForm Noncommercial 1.0.0](LICENSE): free to read, study and use for any noncommercial purpose. Commercial use needs my permission.

## How it was built

Designed and directed by me, Ugonna Ugochukwu-Okeogu David. It was built with the help of AI agents (Anthropic's Claude Opus 5.5 and Claude Sonnet 5.5, through Claude Code) working in my development workflow: I set the architecture, the trust rules and every decision about scope, and the agents wrote and tested the code under my review.
