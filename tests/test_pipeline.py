"""Run the Azure Pipelines review step on a local Git merge with a stub az CLI."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]


class Pipeline(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.temp = Path(tmp.name)
        self.repo = self.temp / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        shutil.copytree(ROOT / ".ado", self.temp / "main/.ado")
        self.pipeline = yaml.safe_load((ROOT / "azure-pipelines.yml").read_text())
        self.job = self.pipeline["jobs"][0]
        self.state = self.temp / "pr.json"
        az = self.temp / "az"
        az.write_text("""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
state = Path(os.environ["AGENT_TEMPDIRECTORY"]) / "pr.json"
pr = json.loads(state.read_text())
assert args[args.index("--org")+1] == "https://dev.azure.com/example/"
if args[:3] == ["repos", "pr", "show"]:
    print(json.dumps(pr))
elif args[:4] == ["repos", "pr", "reviewer", "add"]:
    assert args[args.index("--required")+1] == "true"
    ids = args[args.index("--reviewers")+1:args.index("--org")]
    assert len(ids) == len(set(ids))
    assert not any(r["id"] in ids and r["isRequired"] for r in pr["reviewers"])
    if not os.environ.get("IGNORE_ADD"):
        pr["reviewers"].extend({"id": uid, "isRequired": True} for uid in ids)
        state.write_text(json.dumps(pr))
elif args[:3] == ["devops", "team", "show"]:
    assert args[args.index("--project")+1] == "project"
    name = args[args.index("--team")+1]
    print(json.dumps({"id": {"Data Ops":"group-a", "Analytics":"group-b"}[name]}))
else:
    sys.exit("Unexpected az command " + str(args))
""")
        az.chmod(0o755)

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "user.name=test", "-c", "user.email=test@example.com",
             "-c", "commit.gpgsign=false", *args], cwd=self.repo, text=True).strip()

    def commit(self, user, changes):
        for name, text in changes.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if text is None:
                path.unlink()
            else:
                path.write_text(text)
        self.git("add", "-A")
        self.git("commit", "-qm", "change", "--author", f"{user} <{user}@example.com>")
        return self.git("rev-parse", "HEAD")

    def review(self, changes, author="carol", existing=(), stale=False, ignore_add=False):
        base = self.git("rev-parse", "HEAD")
        self.git("switch", "-qc", "proposed")
        source = self.commit(author, changes)
        self.git("switch", "-q", "main")
        self.git("merge", "--no-ff", "-qm", "test merge", source)
        self.state.write_text(json.dumps({
            "repository": {"id": "repo"}, "status": "active", "targetRefName": "refs/heads/main",
            "lastMergeSourceCommit": {"commitId": "old" if stale else source},
            "lastMergeTargetCommit": {"commitId": base}, "createdBy": {"id": author},
            "reviewers": [{"id": uid, "isRequired": True, "vote": 10} for uid in existing],
        }))
        env = dict(os.environ, PATH=str(self.temp) + os.pathsep + os.environ["PATH"],
                   AGENT_TEMPDIRECTORY=str(self.temp), SYSTEM_PULLREQUEST_PULLREQUESTID="42",
                   ADO_ORG="https://dev.azure.com/example/", TEAM_A="Data Ops", TEAM_B="Analytics",
                   BUILD_REPOSITORY_ID="repo", SYSTEM_PULLREQUEST_SOURCECOMMITID=source,
                   SYSTEM_COLLECTIONURI="https://dev.azure.com/example/", SYSTEM_TEAMPROJECTID="project",
                   IGNORE_ADD="1" if ignore_add else "")
        result = subprocess.run(["bash", "-c", self.job["steps"][-1]["bash"]],
                                env=env, cwd=self.repo, text=True, capture_output=True)
        self.required = [r["id"] for r in json.loads(self.state.read_text())["reviewers"] if r["isRequired"]]
        return result

    def test_schema_step_runs_on_merge_and_rejects_deletion(self):
        for folder in (".ado", "src", "resources"):
            shutil.copytree(ROOT / folder, self.repo / folder, ignore=shutil.ignore_patterns("__pycache__"))
        self.commit("alice", {"README.md": "docs"})
        self.git("switch", "-qc", "change")
        source = self.commit("bob", {"README.md": "updated docs"})
        self.git("switch", "-q", "main")
        self.git("merge", "--no-ff", "-qm", "test merge", source)
        env = dict(os.environ, SYSTEM_PULLREQUEST_SOURCECOMMITID=source, PIP_NO_INDEX="1",
                   AGENT_TEMPDIRECTORY=str(self.temp), PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])
        step = ["bash", "-c", self.job["steps"][-2]["bash"]]
        result = subprocess.run(step, cwd=self.repo, env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        next((self.repo / "src").rglob("*.sql")).unlink()
        result = subprocess.run(step, cwd=self.repo, env=env, text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot be deleted", result.stderr)

    def test_pipeline(self):
        self.assertEqual(self.pipeline["trigger"], "none")
        self.assertIn("PullRequest", self.job["condition"])
        self.assertIn("refs/heads/main", self.job["condition"])
        steps = self.job["steps"]
        self.assertEqual(steps[0]["fetchDepth"], 0)
        self.assertIn("check_sql.py", steps[-2]["bash"])
        self.assertIn("reviewers.sh", steps[-1]["bash"])
        self.assertEqual(steps[-1]["env"]["AZURE_DEVOPS_EXT_PAT"], "$(System.AccessToken)")

    def test_stale_merge(self):
        self.commit("alice", {"databricks.yml": "before"})
        result = self.review({"databricks.yml": "after"}, stale=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.required)

    def test_server_does_not_confirm_required_status(self):
        self.commit("alice", {"databricks.yml": "before"})
        result = self.review({"databricks.yml": "after"}, ignore_add=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("did not confirm", result.stderr)

    def test_folder_parameters(self):
        params = {p["name"]: p["default"] for p in self.pipeline["parameters"]}
        self.assertEqual(params, {"organizationUrl": "$(System.CollectionUri)",
                                  "teamA": "Team_A", "teamB": "Team_B"})
        env = self.job["steps"][-1]["env"]
        for key, param in (("TEAM_A", "teamA"), ("TEAM_B", "teamB"), ("ADO_ORG", "organizationUrl")):
            self.assertEqual(env[key], "${{ parameters." + param + " }}")

    def test_team_a_nested_and_resource(self):
        self.commit("alice", {"resources/team_a.yml": "initial"})
        result = self.review({"src/sql/team_a/path/a b.sql": "x", "resources/team_a.yml": "new"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.required, ["group-a"])

    def test_resource_alone(self):
        self.commit("alice", {"resources/team_b.yml": "initial"})
        result = self.review({"resources/team_b.yml": "updated"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.required, ["group-b"])

    def test_both_teams_keep_existing_vote(self):
        self.commit("alice", {"src/sql/team_a/calc.sql": "y"})
        result = self.review({"src/sql/team_a/calc.sql": "z", "src/sql/team_b/calc.sql": "x"},
                             existing=["group-a"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertCountEqual(self.required, ["group-a", "group-b"])

    def test_shared_config(self):
        self.commit("alice", {"databricks.yml": "before"})
        result = self.review({"databricks.yml": "after"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertCountEqual(self.required, ["group-a", "group-b"])

    def test_no_team_for_docs(self):
        self.commit("alice", {"README.md": "before"})
        result = self.review({"README.md": "after"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.required)
