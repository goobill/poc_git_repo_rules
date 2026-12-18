# Databricks SQL pull request policies

This repository compares four ways to protect a shared Databricks schema.
Choose a platform and decide who should approve changes to existing files.
**Folder ownership** lets teams rotate reviewers through group membership.
**File ownership** requires the person who originally introduced each file.

`main` contains the [Databricks bundle](databricks.yml) and one
[example job](resources/sql_transforms.job.yml) that runs `orders_raw`,
`orders_clean` and `orders_daily` in sequence. The four alternatives live
on separate branches. **No CI policy is installed on this baseline.**

## Choose a branch

| Branch | Who must approve? | How the platform checks approval |
| --- | --- | --- |
| `feature/github_ci_folder_checks` | A member of each affected GitHub team | GitHub Actions checks current team membership and PR reviews. |
| `feature/github_ci_file_owner_check` | Each original creator, identified by the GitHub account linked to the creation commit | GitHub Actions checks each account's review of the latest commit. |
| `feature/ado_folder_checks` | Each affected Azure DevOps project team | Azure Pipelines assigns required teams. Azure Repos checks their votes at completion. |
| `feature/ado_file_owner_check` | Each original creator, matched by Git author email to an Azure DevOps email or principal name | Azure Pipelines assigns required individuals. Azure Repos checks their votes at completion. |

**Known issue in `feature/github_ci_file_owner_check` at `c90f63a`.**
The files are in `src/sql/` and `resources/resource.yml`, but the checker
still expects two team folders and the job references `src/sql/team_a/`.
Schema validation fails before reviews run. The Azure file-owner branch
uses the flat layout consistently.

## What happens on a PR into main?

1. **Check the shared schema.** The SQLGlot checker scans all SQL files in
   the proposed merge, including unchanged files, then compares them with
   the target commit. No Databricks credentials or warehouse are needed.
2. **Find the reviewers.** After validation passes, Git identifies the
   changed paths. The selected policy maps them to teams or creators.
3. **Enforce approvals.** GitHub checks votes in the workflow. On Azure
   DevOps, a successful build confirms reviewer assignment. Votes may
   still be pending in Azure Repos.

| SQL change | Result |
| --- | --- |
| Add a uniquely named table or an explicit output column | Allowed |
| Reuse a column name such as `id` in different tables | Allowed |
| Define the same table twice anywhere in the schema, even with different casing | Blocked |
| Duplicate an output name within a table | Blocked |
| Delete, move or rename a SQL file or an existing table | Blocked |
| Remove, rename or change an existing column, cast or expression | Blocked |
| Use wildcard outputs, qualified target tables, `ALTER` or `DROP` | Blocked |

The checker also protects existing query inputs, CTEs and filters. For
example, adding `MAX(amount) AS largest_order` to the daily aggregate is
allowed, while changing its `WHERE` clause is blocked. This static check
cannot detect a type change made directly in Databricks.

## Folder ownership

Both folder branches define two jobs that use the same catalog and schema.
Update membership in the hosting platform. The repository stores no
developer list.

| Changed path | Required approval |
| --- | --- |
| `src/sql/team_a/**` or `resources/team_a.yml` | Team A |
| `src/sql/team_b/**` or `resources/team_b.yml` | Team B |
| Paths from both teams or `databricks.yml` | Both teams |
| `.github/**` on GitHub, or `.ado/**` and `azure-pipelines.yml` on Azure | Both teams |
| Other paths only, such as `README.md` | No team approval from this policy |

Both teams must be represented. A member of both teams can satisfy both
requirements. The policy does not require two distinct people.

- **GitHub** uses Actions variables `REVIEW_ORG`, `TEAM_A_NAME` and
  `TEAM_B_NAME`. Defaults are the repository owner, `Team_A` and `Team_B`.
  Membership lookup requires `ORG_MEMBERS_READ_TOKEN` or an organization
  secret such as `XYZ_MEMBERS_READ_TOKEN` with Members read access.
- **Azure DevOps** uses pipeline parameters `organizationUrl`, `teamA` and
  `teamB`. Defaults are `$(System.CollectionUri)`, `Team_A` and `Team_B`.
  The URL must match the hosting organization. Teams can be names or IDs.

## File ownership

The rule applies to **every existing file**, including documentation and CI
configuration. Git traces the original addition on the target branch through
detected renames. Later edits do not transfer ownership. A new file has no
prior creator. A copy starts its own history. Squash merges and history
rewrites can change the recorded creator.

If Alice created a SQL file and Bob created its job YAML, a PR changing
both needs Alice and Bob. **Someone else must open that PR.** Neither
branch permits self-approval or substitutes a team when the creator cannot
be identified. One creator can approve multiple files in the same PR.

## Compare or adopt a solution

Inspect a branch without switching your checkout. Substitute any branch
from the table above.

```sh
branch=feature/ado_folder_checks
git show "$branch:README.md"
git diff --stat main..."$branch"
```

Each solution reads its policy scripts from the target commit. Establish
the chosen layout and scripts on the target branch before enabling required
checks. The initial move from `src/*.sql` would otherwise count as a deletion.

- **GitHub Actions** uses `.github/workflows/sql.yml`. Require **Shared schema
  and SQL compatibility** and either **Team approvals** or **File creator
  approvals** on `main`. The latest decisive review must approve the current
  head commit. New pushes, dismissals and requests for changes invalidate
  earlier approvals. The creator check uses the repository token alone.
- **Azure Repos** uses `azure-pipelines.yml`. Set an automatic, required
  [build validation policy](https://learn.microsoft.com/en-us/azure/devops/repos/git/branch-policies)
  on `main`, expire builds when the target changes, disallow requestor
  approval and reset approval votes on new pushes. The build service uses
  `System.AccessToken` to read identities and contribute to PRs. The script
  leaves required reviewers in place if a later push reverts their files.
