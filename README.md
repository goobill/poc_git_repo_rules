# Databricks SQL file creator approval POC

The [workflow](.github/workflows/sql.yml) checks pull requests into `main`.
The SQL folders and job files still separate the two Databricks jobs, which
write to the same catalog and schema. Reviewers are determined per file
across the entire repository.

## Main branch checks

1. **Shared schema and SQL compatibility** checks all proposed SQL files for
   duplicate table names and conflicting column definitions, then compares
   the proposed schema with the base commit.
2. **File creator approvals** runs after the schema check passes. It requests
   each missing review on non-draft PRs. Every creator of a changed existing
   file must approve the current PR head commit. A new push requires fresh
   approvals. A later request for changes or dismissal invalidates approval.

For example, if Alice created a SQL file and Bob created its job YAML,
a PR touching both requires Alice and Bob. One approval covers all files
created by that person. **Someone other than Alice or Bob must open that PR.**
[GitHub prevents PR authors from approving their own PRs](https://docs.github.com/en/pull-requests/how-tos/review-pull-requests/approving-a-pull-request-with-required-reviews).
This policy has no self-approval or team fallback.

## How the workflow identifies creators

- Git compares the proposed merge to the base SHA. Existing files include
  edits, deletions and the original side of a rename. New files have no
  prior creator to approve their addition.
- The [creator check](.github/scripts/check_creators.sh) searches the base history for the commit that introduced
  the file. It follows renames detected by Git across full commits.
  Copies start their own history. Heavy rewrites can prevent rename detection.
- The [GitHub commit API](https://docs.github.com/en/rest/commits/commits#get-a-commit)
  links the creation commit's author to a GitHub account. Review checks
  compare numeric user IDs. A missing account or bot author blocks the check.
  Squashing or rewriting history can change which author Git records.
- The workflow uses the repository token to read commits and reviews and
  request reviewers. It needs no organization membership token. Fork PRs
  with read-only tokens may require manual review requests.

Require both job names on `main` for merge enforcement. Keep branches up to
date so concurrent schema changes are checked together. Both checks run the
scripts from the base commit. The two-folder layout and both policy scripts
must already be present on `main`.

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
