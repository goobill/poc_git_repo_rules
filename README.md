# Azure Repos PRs • Folder ownership

Two Azure DevOps project teams own SQL in a shared Databricks schema.
The pipeline uses the existing teams. Changing team membership in Azure
DevOps requires no edits to this repository.

| Changed path | Required reviewers | Databricks job |
| --- | --- | --- |
| `src/sql/team_a/**` or `resources/team_a.yml` | Team A | `team_a_sql_transforms` |
| `src/sql/team_b/**` or `resources/team_b.yml` | Team B | `team_b_sql_transforms` |
| Both sets of paths, `.ado/**`, `azure-pipelines.yml` or `databricks.yml` | Both teams | Shared configuration |

The pipeline parameters `teamA` and `teamB` default to `Team_A` and `Team_B`.
Use existing Azure DevOps team names or IDs. `organizationUrl` defaults to
`$(System.CollectionUri)` and must match the organization hosting the PR.
Azure Repos rolls member votes up to their team. A member of both teams can
represent both. Each team must have reviewers other than the PR author.

Add transforms under the owning team's folder and reference them in that
team's resource file. Use explicit output columns, unqualified table names
and the shared catalog and schema parameters.

## Main branch validation

[azure-pipelines.yml](azure-pipelines.yml) runs on Azure DevOps Services with
Azure Repos Git. It uses the organization and project of the running pipeline.
Both steps run only for PR validation builds targeting `refs/heads/main`.

1. The schema check compares Git's proposed merge against its target parent.
   It scans all SQL files for duplicate table names and conflicting columns.
   New tables and explicit output columns are allowed. Removing or moving
   SQL files, renaming tables, altering existing expressions or changing
   query inputs fails validation. The check is static and needs no warehouse.
2. After a successful check, [reviewers.sh](.ado/reviewers.sh) verifies the PR
   still matches the tested commits. It adds missing reviewers using
   [az repos pr reviewer add --required true](https://learn.microsoft.com/en-us/cli/azure/repos/pr/reviewer#az-repos-pr-reviewer-add)
   and confirms that Azure Repos marks them required. A green build means
   assignment succeeded. Azure Repos enforces the votes at PR completion.
   The script never casts votes or removes reviewers. A reviewer can remain
   required if a later push reverts their files.

### Azure Repos prerequisites

- Establish this branch's layout and `.ado/` scripts on the baseline branch
  before activating enforcement. Each build runs the policy scripts from
  the target commit. Protect the pipeline YAML and restrict the build
  identity's permissions, as Azure Pipelines evaluates YAML from the PR.
- Use an automatic, required **Build validation** policy on `main` with no
  path filter and immediate expiration when the target changes. Azure Repos
  [uses branch policies for PR validation](https://learn.microsoft.com/en-us/azure/devops/pipelines/repos/azure-repos-git#pr-triggers).
- Under [branch policies](https://learn.microsoft.com/en-us/azure/devops/repos/git/branch-policies),
  disallow requestor approval and select **Reset all approval votes** on
  source changes. Restrict policy bypass. Dynamically assigned reviewers
  can be changed by users with sufficient access. For tamper-resistant
  enforcement, protect reviewer assignments with a server-side policy.
- The review step uses `System.AccessToken` through the Azure DevOps CLI
  extension on the Microsoft-hosted Ubuntu agent. The build service needs
  repository read access, **Contribute to pull requests**, and access to
  resolve reviewer identities. No personal token is stored in the repository.

## Local checks

Use Python 3.13, Bash, Git and jq. The tests simulate the Azure CLI.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r .ado/requirements.txt
python -m unittest discover -s tests -v
python .ado/check_sql.py .
# Optionally compare with a clean checkout of the baseline.
python .ado/check_sql.py . --base /path/to/main
```

## Databricks

Use an existing SQL warehouse and a dedicated output schema. The example
jobs replace their Delta tables on each run.

```sh
export DATABRICKS_CONFIG_PROFILE=poc-dev
export BUNDLE_VAR_warehouse_id='your-warehouse-id'
export BUNDLE_VAR_catalog='your_catalog'
export BUNDLE_VAR_schema='poc_shared'
databricks bundle validate -t dev --strict
databricks bundle deploy -t dev
databricks bundle run -t dev team_a_sql_transforms
databricks bundle run -t dev team_b_sql_transforms
```
