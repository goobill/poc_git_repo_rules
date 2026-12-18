# Databricks SQL team ownership POC

The [GitHub Actions workflow](.github/workflows/sql.yml) checks pull requests
into `main`. Both Databricks jobs write to one catalog and schema.

The workflow reads three optional GitHub Actions variables. `REVIEW_ORG`
defaults to the repository owner. `TEAM_A_NAME` and `TEAM_B_NAME` default to
`Team_A` and `Team_B`. Use the exact team display names, including spaces.
Changing the names leaves the SQL paths and Databricks job keys unchanged.

| Changed path | Required approval | Databricks job key |
| --- | --- | --- |
| [Team A SQL](src/sql/team_a/) or [team_a.yml](resources/team_a.yml) | `TEAM_A_NAME` | `team_a_sql_transforms` |
| [Team B SQL](src/sql/team_b/) or [team_b.yml](resources/team_b.yml) | `TEAM_B_NAME` | `team_b_sql_transforms` |
| Both teams' paths, `.github/**` or `databricks.yml` | Both teams | Shared configuration |

## Main branch checks

- **Shared schema and SQL compatibility** scans the entire proposed merge
  for duplicate table names and conflicting column definitions. It then
  compares existing tables and columns against the base commit. Column
  names are scoped to their table, so separate tables may each have an `id`.
- **Team approvals** runs only after the schema check passes. It uses `git diff` on the test merge, including both sides
  of a rename. It requests missing team reviews on non-draft PRs. Each
  affected team must have a member whose latest decisive review approves
  the current head commit. The author cannot approve their own PR.
  Submitting or dismissing a review triggers a fresh check.

The approval check reads [team membership](https://docs.github.com/en/rest/teams/members#list-team-members)
with `ORG_MEMBERS_READ_TOKEN` (organization Members read). It also accepts
an organization-specific secret such as `XYZ_MEMBERS_READ_TOKEN` for XYZ.
It uses the repository token for PR reviews. It fails closed when team membership is
unavailable, including fork PRs without secrets. No developer list is kept in Git.

Both job names must be required status checks on `main` to block merges.
Requiring up-to-date branches ensures concurrent changes are checked together.
The workflow reads the SQL policy and dependencies from `main`, which must
already contain the two-team layout and checker.

## Write a transform

Add a file under your team's folder. Use a unique, unqualified table name
and explicit output columns. Add a SQL task with the relative file path
and any dependencies to your team's YAML to run it.

```sql
USE CATALOG IDENTIFIER(:catalog);
USE SCHEMA IDENTIFIER(:schema);

CREATE OR REPLACE TABLE paid_orders USING DELTA AS
SELECT order_id, order_date, amount
FROM orders_clean
WHERE status = 'paid';
```

The [workflow](.github/workflows/sql.yml) runs the checker from the base commit
against the proposed merge, without Databricks credentials. It checks all SQL
files, including unchanged files in the other team's folder.

- Add new tables or new named columns to an existing SELECT or explicit
  CREATE TABLE column list. Table names are unique regardless of case.
- Keep existing SQL paths, table names, column definitions, casts and expressions.
  Renaming a file counts as deletion. Formatting and comments may change.
- Use the shared catalog and schema setup shown above. The first task can
  also create the schema as in [orders_raw.sql](src/sql/team_a/orders_raw.sql).
  Wildcard outputs, dynamic table names, ALTER and DROP are rejected.
- This is a conservative source check. You may add fields to named VALUES
  rows. Existing query inputs, CTEs and filters must stay unchanged because
  they can affect an existing output. It cannot detect changes to external data types
  made outside Git or validate the live Databricks schema.

## Run checks locally

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r .github/scripts/requirements.txt
python -m unittest discover -s tests -v
python .github/scripts/check_sql.py .
# For the deletion and compatibility checks, supply a clean copy of main.
python .github/scripts/check_sql.py . --base /path/to/main
```

## Run the bundle

Use a Pro or Serverless warehouse and a dedicated schema. Both jobs
**replace** their three example Delta tables on each run. Team A writes
`orders_raw`, `orders_clean` and `orders_daily`. Team B uses the same names
with a `team_b_` prefix.

```sh
databricks auth login --host https://your-workspace-host --profile poc-dev
export DATABRICKS_CONFIG_PROFILE=poc-dev
export BUNDLE_VAR_warehouse_id='your-warehouse-id'
export BUNDLE_VAR_catalog='your_catalog'
export BUNDLE_VAR_schema='poc_shared'

databricks bundle validate -t dev --strict
databricks bundle deploy -t dev
databricks bundle run -t dev team_a_sql_transforms
databricks bundle run -t dev team_b_sql_transforms
```

The schema is a required bundle variable. If using `-t prod`, choose the
production profile and output location explicitly before deploying.
