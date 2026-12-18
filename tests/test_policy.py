import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github/scripts"))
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
        self.a = self.root / "src/sql/team_a"
        self.b = self.root / "src/sql/team_b"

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
        path = Path("src/sql/team_b/extra.sql")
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

    def test_wrong_team_or_schema(self):
        path = self.root / "resources/team_a.yml"
        original = path.read_text()
        path.write_text(original.replace("sql/team_a/", "sql/team_b/"))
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


class GitHubPolicy(unittest.TestCase):
    """Exercise the actual shell steps with local Git and a simulated gh API."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.workflow = yaml.load((ROOT / ".github/workflows/sql.yml").read_text(), Loader=yaml.BaseLoader)
        steps = self.workflow["jobs"]["reviews"]["steps"]
        self.diff, self.approvals = (s["run"] for s in steps if "run" in s)

    def test_main_only(self):
        self.assertEqual(self.workflow["on"]["pull_request"]["branches"], ["main"])
        self.assertIn("dismissed", self.workflow["on"]["pull_request_review"]["types"])
        for job in self.workflow["jobs"].values():
            self.assertEqual(job["if"], "github.event.pull_request.base.ref == 'main'")

    def test_schema_before_reviews(self):
        jobs = self.workflow["jobs"]
        self.assertNotIn("needs", jobs["schema"])
        self.assertEqual(jobs["reviews"]["needs"], "schema")

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "user.name=test", "-c", "user.email=test@example.com",
             "-c", "commit.gpgsign=false", *args], cwd=self.root, text=True).strip()

    def test_paths(self):
        self.git("init", "-q")
        self.git("commit", "--allow-empty", "-qm", "base")
        for old, path, a, b in [
            (None, "README.md", False, False),
            (None, "resources/team_a.yml", True, False),
            (None, "resources/team_b.yml", False, True),
            (None, "src/sql/team_a/sub/a b.sql", True, False),
            ("src/sql/team_a/sub/a b.sql", "src/sql/team_b/new.sql", True, True),
            ("src/sql/team_b/new.sql", None, False, True),
            (None, "databricks.yml", True, True),
        ]:
            with self.subTest(path=path):
                base = self.git("rev-parse", "HEAD")
                if old:
                    (self.root / old).unlink()
                if path:
                    dest = self.root / path
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_text("example")
                self.git("add", "-A")
                self.git("commit", "-qm", "change")
                output = self.root / "output"
                output.write_text("")
                env = dict(os.environ, RUNNER_TEMP=str(self.root), BASE_SHA=base, GITHUB_OUTPUT=str(output))
                subprocess.run(["bash", "-c", self.diff], cwd=self.root, env=env, check=True)
                self.assertEqual(output.read_text(), f"team_a={a}\nteam_b={b}\n".lower())

    def reviews(self, records, need_b=True, event="pull_request_review",
                org="XYZ", team_a="Team_A", team_b="Team_B"):
        fake_gh = r"""
        gh() {
          case "$*" in
            *requested_reviewers*) jq -r '.team_reviewers[]' >> requests ;;
            *reviews*) echo "$REVIEWS" ;;
            *orgs/XYZ/teams\?*) echo '[[{"name":"Team_A","slug":"team-a"}],[{"name":"Team_B","slug":"team_b"}]]' ;;
            *orgs/acme/teams\?*) echo '[[{"name":"Data Ops","slug":"ops"},{"name":"BI","slug":"bi"}]]' ;;
            *orgs/XYZ/teams/team-a/members*|*orgs/acme/teams/ops/members*) echo alice ;;
            *orgs/XYZ/teams/team_b/members*|*orgs/acme/teams/bi/members*) echo bob ;;
            *) return 2 ;;
          esac
        }
        """
        payload = self.root / "event.json"
        payload.write_text('{"pull_request":{"draft":false,"requested_teams":[]}}')
        reviews = [{"user": {"login": user}, "state": state, "commit_id": sha}
                   for user, state, sha in records]
        env = dict(os.environ, REVIEWS=json.dumps([reviews]), HEAD_SHA="new", AUTHOR="author",
                   MEMBERS_TOKEN="test", GITHUB_REPOSITORY=f"{org}/test", PR_NUMBER="1",
                   REVIEW_ORG=org, TEAM_A_NAME=team_a, TEAM_B_NAME=team_b,
                   GITHUB_EVENT_NAME=event, GITHUB_EVENT_PATH=str(payload), RUNNER_TEMP=str(self.root),
                   NEED_A="true", NEED_B=str(need_b).lower())
        return subprocess.run(["bash", "-c", fake_gh + self.approvals], cwd=self.root,
                              env=env, text=True, capture_output=True)

    def test_approvals(self):
        a = ("alice", "APPROVED", "new")
        b = ("bob", "APPROVED", "new")
        for records, need_b, passed in [
            ([a], False, True), ([b], False, False), ([a], True, False),
            ([a, b], True, True), ([a, b, ("alice", "COMMENTED", "new")], True, True),
            ([("alice", "APPROVED", "old")], False, False),
            ([a, ("alice", "CHANGES_REQUESTED", "new")], False, False),
            ([a, ("alice", "DISMISSED", "new")], False, False),
        ]:
            with self.subTest(records=records):
                result = self.reviews(records, need_b)
                self.assertEqual(result.returncode, 0 if passed else 1, result.stderr)
                if not passed:
                    self.assertIn("Missing approval", result.stdout)

    def test_request_missing_reviews(self):
        result = self.reviews([], event="pull_request")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual((self.root / "requests").read_text().splitlines(), ["team-a", "team_b"])

    def test_configurable_owners(self):
        for key in ("REVIEW_ORG", "TEAM_A_NAME", "TEAM_B_NAME"):
            self.assertIn(f"vars.{key}", self.workflow["env"][key])
        result = self.reviews([("alice", "APPROVED", "new")], event="pull_request",
                              org="acme", team_a="Data Ops", team_b="BI")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Approved by acme/Data Ops", result.stdout)
        self.assertIn("Missing approval from acme/BI", result.stdout)
        self.assertEqual((self.root / "requests").read_text().splitlines(), ["bi"])
