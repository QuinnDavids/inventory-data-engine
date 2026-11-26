"""Domain packs: the vocabulary and table builders for one product (inventory first).

The core engine (`engine.core`) never names a field, unit or table. Each pack supplies:
  FIELDS        the concepts a column can mean, with their synonyms and value type
  KINDS         the kinds of record a sheet can hold, with the columns each needs
  SILVER_DDL    the pack's silver tables (SILVER_TABLES hold rows of files; LOOKUP_TABLES, optional,
                describe the business as a whole, such as its products)
  build         turns mapped, parsed rows into those tables
  SCHEMAS       pandera checks per table, and row_checks for checks that need the whole business
  ISSUE_TEXT    plain-English reason per issue code (ISSUE_FIELD: whose written value to quote)
  IDENTITY_FIELDS  what a row must name to be a record (a total line names none of them)
  report_sheets(wb, con, business, health)  the Excel sheets about the business's own numbers
  REPORT_NAME / ISSUE_LABELS  the workbook's name, and a short plain label per issue code
"""

from __future__ import annotations

from importlib import import_module
from types import ModuleType


def get_pack(domain: str) -> ModuleType:
    return import_module(f"engine.domains.{domain}")
