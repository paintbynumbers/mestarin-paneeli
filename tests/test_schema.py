"""The data warehouse views are defined twice: in app/db.py (postgres_dw_view_sql, used when the
app creates the schema itself) and in schema/postgresql.sql (run by hand). They must stay identical."""

import re
from pathlib import Path

from app.db import postgres_dw_view_sql

SCHEMA_FILE = Path(__file__).resolve().parent.parent / "schema" / "postgresql.sql"
VIEW_RE = re.compile(r"CREATE\s+OR\s+REPLACE\s+VIEW\s+(\w+)\s.*?;", re.IGNORECASE | re.DOTALL)


def _normalize(sql: str) -> str:
    sql = re.sub(r"--[^\n]*", "", sql)          # comments
    sql = re.sub(r"\s+", " ", sql).strip()      # whitespace
    return sql.rstrip(";").strip()


def _views_by_name(statements: list[str]) -> dict[str, str]:
    out = {}
    for stmt in statements:
        m = VIEW_RE.search(stmt + ";")
        assert m, f"Not a CREATE OR REPLACE VIEW statement: {stmt[:80]}"
        out[m.group(1).lower()] = _normalize(m.group(0))
    return out


def test_dw_views_match_schema_file():
    in_file = _views_by_name([m.group(0) for m in VIEW_RE.finditer(SCHEMA_FILE.read_text(encoding="utf-8"))])
    in_code = _views_by_name(postgres_dw_view_sql())
    assert in_code, "postgres_dw_view_sql() returned no views"
    assert sorted(in_code) == sorted(in_file), "The two places define different sets of views"
    for name, sql in in_code.items():
        assert sql == in_file[name], (
            f"View {name} differs between app/db.py and schema/postgresql.sql:\n"
            f"  code: {sql}\n  file: {in_file[name]}"
        )


def test_dw_views_use_prefix_for_every_table():
    # Every table reference must get the DB_SCHEMA prefix, otherwise the views break in a named schema.
    for stmt in postgres_dw_view_sql('"s".'):
        refs = re.findall(r"\b(?:FROM|JOIN|VIEW)\s+(\S+)", stmt, re.IGNORECASE)
        assert refs and all(r.startswith('"s".') for r in refs), refs
