"""Unit tests for Oracle SQL validation helpers (no DB required)."""

import unittest

import click

from dbadmin.operations import (
    _oracle_schema_name_safe,
    _validate_oracle_explain_sql,
    _validate_oracle_sql_id,
)
from dbadmin.operations.doris_operations import _validate_doris_query_id


class TestOracleExplainValidation(unittest.TestCase):
    def test_allows_select(self) -> None:
        self.assertTrue(_validate_oracle_explain_sql("SELECT 1 FROM dual").upper().startswith("SELECT"))

    def test_allows_with(self) -> None:
        s = _validate_oracle_explain_sql("WITH w AS (SELECT 1 x FROM dual) SELECT x FROM w")
        self.assertIn("WITH", s.upper())

    def test_rejects_non_select(self) -> None:
        with self.assertRaises(click.ClickException):
            _validate_oracle_explain_sql("DELETE FROM t")

    def test_rejects_semicolon(self) -> None:
        with self.assertRaises(click.ClickException):
            _validate_oracle_explain_sql("SELECT 1 FROM dual; SELECT 2 FROM dual")


class TestOracleSqlId(unittest.TestCase):
    def test_valid(self) -> None:
        self.assertEqual(_validate_oracle_sql_id("abc123def4567"), "abc123def4567")

    def test_rejects_bad(self) -> None:
        with self.assertRaises(click.ClickException):
            _validate_oracle_sql_id("bad id")
        with self.assertRaises(click.ClickException):
            _validate_oracle_sql_id("x" * 14)


class TestDorisQueryId(unittest.TestCase):
    def test_valid(self) -> None:
        self.assertIn(
            "327167e0",
            _validate_doris_query_id("327167e0db4749a9-adce3b3d770b2bb1"),
        )

    def test_rejects_short(self) -> None:
        with self.assertRaises(click.ClickException):
            _validate_doris_query_id("short")


class TestOracleSchemaName(unittest.TestCase):
    def test_safe(self) -> None:
        self.assertTrue(_oracle_schema_name_safe("MY_SCHEMA"))
        self.assertTrue(_oracle_schema_name_safe("HR"))

    def test_unsafe(self) -> None:
        self.assertFalse(_oracle_schema_name_safe("x-y"))
        self.assertFalse(_oracle_schema_name_safe("'; DROP--"))


if __name__ == "__main__":
    unittest.main()
