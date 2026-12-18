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
        self.temp = Path(tmp.name)
        self.root = self.temp / "repo"
        self.root.mkdir()
        self.git("init", "-q")
        self.authors = {}
        mock = self.temp / "gh"
        mock.write_text("""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

data = json.loads(os.environ["MOCK_API"])
if sys.argv[1:3] == ["pr", "edit"]:
    assert sys.argv[3:7] == ["1", "--repo", "XYZ/test", "--add-reviewer"]
    Path(os.environ["RUNNER_TEMP"], "request").write_text(sys.argv[7])
    sys.exit(0)
route = next(arg for arg in sys.argv if arg.startswith("repos/"))
if "/commits/" in route:
    print(json.dumps({"author": data["authors"][route.split("/")[-1]]}))
elif route.endswith("/reviews?per_page=100"):
    print(json.dumps(data["reviews"]))
else:
    sys.exit("Unexpected API call: " + route)
""")
        mock.chmod(0o755)
        self.workflow = yaml.load((ROOT / ".github/workflows/sql.yml").read_text(), Loader=yaml.BaseLoader)
        steps = self.workflow["jobs"]["reviews"]["steps"]
        self.approvals = steps[-1]["run"]
        script = ".github/scripts/check_creators.sh"
        self.commit("alice", {script: (ROOT / script).read_text()})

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

    def commit(self, user, changes):
        for name, content in changes.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if content is None:
                path.unlink()
            else:
                path.write_text(content)
        self.git("add", "-A")
        self.git("commit", "-qm", "change", "--author", f"{user} <{user}@example.com>")
        sha = self.git("rev-parse", "HEAD")
        self.authors[sha] = self.user(user)
        return sha

    @staticmethod
    def user(login):
        return {"id": {"alice": 1, "bob": 2, "carol": 3}[login], "login": login, "type": "User"}

    def run_policy(self, base, records=(), author="carol", pending=(), draft=False, event="pull_request"):
        head = self.git("rev-parse", "HEAD")
        pr = {"number": 1, "user": self.user(author), "base": {"sha": base}, "head": {"sha": head},
              "draft": draft, "requested_reviewers": [self.user(name) for name in pending]}
        payload = self.temp / "event.json"
        payload.write_text(json.dumps({"pull_request": pr}))
        pages = [[{"user": self.user(name), "state": state, "commit_id": sha or head}]
                 for name, state, sha in records]
        env = dict(os.environ, BASE_SHA=base, GITHUB_REPOSITORY="XYZ/test", RUNNER_TEMP=str(self.temp),
                   GITHUB_EVENT_PATH=str(payload), GITHUB_EVENT_NAME=event,
                   MOCK_API=json.dumps({"authors": self.authors, "reviews": pages}),
                   PATH=str(self.temp) + os.pathsep + os.environ["PATH"])
        request = self.temp / "request"
        request.unlink(missing_ok=True)
        result = subprocess.run(["bash", "-eo", "pipefail", "-c", self.approvals],
                                cwd=self.root, env=env, text=True, capture_output=True)
        self.requested = request.read_text().split(",") if request.exists() else []
        return result

    def test_creator_not_last_editor(self):
        path = "src/sql/team_a/a b.sql"
        self.commit("alice", {path: "original", "README.md": "docs"})
        base = self.commit("bob", {path: "edited"})
        self.commit("carol", {path: "new", "README.md": "update"})
        result = self.run_policy(base, [("bob", "APPROVED", None)])
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.requested, ["alice"])
        result = self.run_policy(base, [("alice", "APPROVED", None)], event="pull_request_review")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_rename_and_copy_have_distinct_creators(self):
        self.commit("alice", {"original": "first"})
        base = self.commit("bob", {"original": None, "renamed": "first", "copy": "first plus"})
        self.commit("carol", {"renamed": "edited", "copy": "edited copy"})
        result = self.run_policy(base, [("alice", "APPROVED", None)])
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("renamed requires @alice", result.stderr)
        self.assertEqual(self.requested, ["bob"])
        result = self.run_policy(base, [("alice", "APPROVED", None), ("bob", "APPROVED", None)])
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_new_files_and_deletion(self):
        base = self.commit("alice", {"resources/team_a.yml": "x"})
        self.commit("carol", {"new": "new"})
        self.assertEqual(self.run_policy(base).returncode, 0)
        self.commit("carol", {"resources/team_a.yml": None})
        self.assertEqual(self.run_policy(base).returncode, 1)
        self.assertEqual(self.requested, ["alice"])

    def test_policy_comes_from_base(self):
        base = self.git("rev-parse", "HEAD")
        self.commit("carol", {".github/scripts/check_creators.sh": "exit 0"})
        self.assertEqual(self.run_policy(base).returncode, 1)
        self.assertEqual(self.requested, ["alice"])

    def test_creator_cannot_open_pr(self):
        base = self.commit("alice", {"README.md": "x"})
        self.commit("alice", {"README.md": "y"})
        result = self.run_policy(base, [("alice", "APPROVED", None)], author="alice")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Someone else must open", result.stdout)
        self.assertFalse(self.requested)

    def test_missing_github_author(self):
        base = self.commit("alice", {"README.md": "x"})
        self.authors[base] = None
        self.commit("carol", {"README.md": "y"})
        result = self.run_policy(base)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no linked human", result.stderr)

    def test_latest_approval_for_current_commit(self):
        base = self.commit("alice", {"file": "x"})
        self.commit("carol", {"file": "y"})
        approved = ("alice", "APPROVED", None)
        for records, expected in [
            ([("alice", "APPROVED", base)], 1),
            ([approved, ("alice", "COMMENTED", None)], 0),
            ([approved, ("alice", "CHANGES_REQUESTED", None)], 1),
            ([approved, ("alice", "DISMISSED", None)], 1),
        ]:
            with self.subTest(records=records):
                result = self.run_policy(base, records, event="pull_request_review")
                self.assertEqual(result.returncode, expected, result.stderr)
                self.assertFalse(self.requested)

    def test_no_duplicate_or_draft_requests(self):
        base = self.commit("alice", {"file": "x"})
        self.commit("carol", {"file": "y"})
        for kwargs in ({"draft": True}, {"pending": ["alice"]}):
            result = self.run_policy(base, **kwargs)
            self.assertEqual(result.returncode, 1)
            self.assertFalse(self.requested)

    def test_batch_requests_once_per_creator(self):
        self.commit("alice", {"a": "one", "b": "two"})
        base = self.commit("bob", {"c": "three"})
        self.commit("carol", {"a": "four", "b": "five", "c": "six"})
        result = self.run_policy(base)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertCountEqual(self.requested, ["alice", "bob"])
