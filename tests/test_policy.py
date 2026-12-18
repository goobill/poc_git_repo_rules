import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".ado"))
import check_sql

HEADER = "USE CATALOG IDENTIFIER(:catalog); USE SCHEMA IDENTIFIER(:schema);\n"


class SQLPolicy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name) / "base"
        self.root = Path(tmp.name) / "proposed"
        for folder in ["resources", "src"]:
            shutil.copytree(ROOT / folder, self.base / folder)
        shutil.copytree(self.base, self.root)
        self.a = self.root / "src/sql"
        self.b = self.root / "src/sql/other"
        self.b.mkdir()

    def problems(self):
        return "\n".join(check_sql.check(self.root, self.base))

    def test_additive_and_formatting(self):
        daily = self.a / "orders_daily.sql"
        daily.write_text(daily.read_text().replace("count(*)", "-- count\n  COUNT( * )")
                         .replace("AS revenue", "AS revenue, max(amount) AS largest"))
        (self.b / "new.sql").write_text(HEADER + "CREATE TABLE extra (id BIGINT) USING DELTA;")
        self.assertEqual(self.problems(), "")

    def test_removed_file(self):
        (self.a / "orders_raw.sql").rename(self.a / "other.sql")
        self.assertIn("cannot be deleted or renamed", self.problems())

    def test_new_column_in_sample_rows(self):
        raw = self.a / "orders_raw.sql"
        sql = raw.read_text().replace("  order_id,", "  order_id, currency,")
        sql = sql.replace("AS orders(order_id,", "AS orders(order_id, currency,")
        sql = sql.replace(", DATE '", ", 'USD', DATE '")
        raw.write_text(sql)
        self.assertEqual(self.problems(), "")
        raw.write_text(sql.replace("12.50", "'changed'"))
        self.assertIn("query inputs", self.problems())

    def test_existing_column_changes(self):
        path = self.a / "orders_clean.sql"
        original = path.read_text()
        for old, new in [
            ("DECIMAL(18, 2)", "DECIMAL(18, 3)"),
            ("lower", "upper"), ("AS status", "AS state"), ("order_id,", ""),
            ("orders_raw", "team_b_orders_raw"), ("orders_clean", "new_table"),
            ("order_id,", "*,"),
        ]:
            with self.subTest(change=new):
                path.write_text(original.replace(old, new))
                self.assertTrue(self.problems())

    def test_ddl(self):
        path = Path("src/sql/extra.sql")
        ddl = HEADER + "CREATE TABLE extra (id INT) USING DELTA;"
        (self.base / path).write_text(ddl)
        (self.root / path).write_text(ddl.replace("id INT", "id INT, note STRING"))
        self.assertEqual(self.problems(), "")
        (self.root / path).write_text(ddl.replace("INT", "BIGINT"))
        self.assertIn("extra.id", self.problems())

    def test_duplicates_and_unsupported_statements(self):
        for sql, expected in [
            ("CREATE TABLE `ORDERS_DAILY` (x INT)", "duplicate table"),
            ("CREATE TABLE x (a INT); CREATE TABLE x (b INT)", "duplicate table"),
            ("CREATE TABLE x AS SELECT 1 AS a, 2 AS A", "duplicate output"),
            ("CREATE TABLE different.x (a INT)", "unqualified"),
            ("CREATE TABLE x AS SELECT * FROM orders_clean", "wildcards"),
            ("ALTER TABLE orders_daily DROP COLUMN revenue", "only CREATE"),
            ("DROP TABLE orders_clean", "only CREATE"),
        ]:
            with self.subTest(statement=sql):
                (self.b / "new.SQL").write_text(HEADER + sql)
                self.assertIn(expected, self.problems())

    def test_wrong_path_or_schema(self):
        path = self.root / "resources/resource.yml"
        original = path.read_text()
        path.write_text(original.replace("src/sql/", "src/missing/"))
        self.assertIn("expected a SQL file", self.problems())
        path.write_text(original.replace("${var.schema}", "another_schema"))
        self.assertIn("shared schema", self.problems())

    def test_schema_conflicts_across_files(self):
        (self.a / "one.sql").write_text(HEADER + "CREATE TABLE events (id BIGINT)")
        (self.b / "two.sql").write_text(HEADER + "CREATE TABLE EVENTS (ID STRING)")
        errors = "\n".join(check_sql.check(self.root))
        self.assertIn("duplicate table events", errors)
        self.assertIn("conflicting columns: id", errors)
        (self.b / "two.sql").write_text(HEADER + "CREATE TABLE customers (id STRING)")
        self.assertEqual(check_sql.check(self.root), [])
