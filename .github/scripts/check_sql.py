"""Check a DAB checkout, optionally comparing with a second checkout of main."""

import argparse
import sys
from pathlib import Path

import sqlglot
import yaml
from sqlglot import exp
from sqlglot.errors import SqlglotError

TEAMS = ("team_a", "team_b")
DIALECT = "databricks"


def canonical(node):
    return node.sql(dialect=DIALECT, comments=False, normalize=True)


def setup_statement(sql):
    return canonical(sqlglot.parse_one(sql, read=DIALECT))


USE_CATALOG = setup_statement("USE CATALOG IDENTIFIER(:catalog)")
CREATE_SCHEMA = setup_statement("CREATE SCHEMA IF NOT EXISTS IDENTIFIER(:schema)")
USE_SCHEMA = setup_statement("USE SCHEMA IDENTIFIER(:schema)")


def contract(statement):
    if not isinstance(statement, exp.Create) or statement.kind != "TABLE":
        raise ValueError("only CREATE TABLE statements are allowed after schema setup")

    target = statement.this
    query = statement.expression
    if isinstance(target, exp.Schema) and query is None:
        fields = target.expressions
        target = target.this
        if not all(isinstance(field, exp.ColumnDef) for field in fields):
            raise ValueError("expected explicit column definitions")
    elif isinstance(query, exp.Select):
        fields = query.expressions
        if any(f.unalias().is_star or not isinstance(f, (exp.Column, exp.Alias)) for f in fields):
            raise ValueError("name every SELECT output explicitly, without wildcards")
        # Keep the source and nested expressions in the contract so changing a
        # cast inside a CTE cannot silently change an unchanged outer column.
        query.set("expressions", [])
    else:
        raise ValueError("use explicit column definitions or AS SELECT")

    if (not isinstance(target, exp.Table) or len(target.parts) != 1
            or not isinstance(target.this, exp.Identifier)):
        raise ValueError("use a static, unqualified table name in the shared schema")

    columns = {}
    for field in fields:
        name = field.alias_or_name.casefold()
        if not name:
            raise ValueError(f"{target.name}: missing output name")
        if name in columns:
            raise ValueError(f"{target.name}: duplicate output column {name!r} "
                             f"({columns[name]} vs {canonical(field)})")
        columns[name] = canonical(field)
    if not columns:
        raise ValueError(f"{target.name}: no columns found")
    return target.name.casefold(), (columns, query)


def same_inputs(before, after):
    """Ignore added fields in named VALUES sources, preserving existing cells."""
    if before is None or after is None:
        return before is after
    for old, new in zip(before.find_all(exp.Values), after.find_all(exp.Values)):
        names = old.alias_column_names
        updated = new.alias_column_names
        if not names or names == updated:
            continue
        if (not set(names).issubset(updated)
                or len(set(n.casefold() for n in updated)) != len(updated)):
            return False
        keep = [updated.index(name) for name in names]
        alias = new.args["alias"]
        alias.set("columns", [alias.args["columns"][i] for i in keep])
        for row in new.expressions:
            if len(row.expressions) != len(updated):
                return False
            row.set("expressions", [row.expressions[i] for i in keep])
    return canonical(before) == canonical(after)


def parse_file(path):
    statements = [
        s for s in sqlglot.parse(path.read_text(), read=DIALECT)
        if s is not None and not isinstance(s, exp.Semicolon)
    ]
    setup = [canonical(s) for s in statements[:3]]
    if setup[:1] != [USE_CATALOG]:
        raise ValueError("start with USE CATALOG IDENTIFIER(:catalog)")
    index = 1
    if setup[1:2] == [CREATE_SCHEMA]:
        index += 1
    if setup[index:index + 1] != [USE_SCHEMA]:
        raise ValueError("expected USE SCHEMA IDENTIFIER(:schema)")
    if len(statements) <= index + 1:
        raise ValueError("no table definition found")
    for statement in statements[index + 1:]:
        yield contract(statement)


def sql_files(root):
    return {
        path.relative_to(root) for path in root.rglob("*")
        if path.suffix.lower() == ".sql" and (path.is_file() or path.is_symlink())
        and ".git" not in path.relative_to(root).parts
    }


def inventory(root, paths, errors):
    tables = {}
    for path in sorted(paths):
        if path.parts[:2] != ("src", "sql") or len(path.parts) < 4 or path.parts[2] not in TEAMS:
            errors.append(f"{path}: SQL must be under src/sql/team_a or src/sql/team_b")
            continue
        try:
            if (root / path).is_symlink():
                raise ValueError("SQL symlinks are not allowed")
            for name, definition in parse_file(root / path):
                if name in tables:
                    original, existing, _ = tables[name]
                    columns, _ = definition
                    conflicts = sorted(k for k in existing.keys() & columns.keys()
                                       if existing[k] != columns[k])
                    message = f"{path}: duplicate table {name}, already defined in {original}"
                    if conflicts:
                        message += f" (conflicting columns: {', '.join(conflicts)})"
                    errors.append(message)
                else:
                    tables[name] = (path, *definition)
        except (ValueError, SqlglotError, OSError) as error:
            errors.append(f"{path}: {error}")
    return tables


def check_resources(root, paths, errors):
    expected = {root / "resources" / f"{team}.yml" for team in TEAMS}
    for path in sorted(set((root / "resources").glob("*.yml")) - expected):
        errors.append(f"{path}: use the owning team's resource file")
    for team in TEAMS:
        path = root / "resources" / f"{team}.yml"
        try:
            if path.is_symlink():
                raise ValueError("resource symlinks are not allowed")
            document = yaml.safe_load(path.read_text())
            if set(document) != {"resources"} or set(document["resources"]) != {"jobs"}:
                raise ValueError("team files must only define jobs")
            jobs = document["resources"]["jobs"]
            for key, job in jobs.items():
                if not key.startswith(team + "_"):
                    raise ValueError(f"{key}: prefix job keys with {team}_")
                params = {p["name"]: p["default"] for p in job["parameters"]}
                for name in ("catalog", "schema"):
                    if params.get(name) != "${var." + name + "}":
                        raise ValueError(f"{key}: use the shared {name} variable")
                for task in job["tasks"]:
                    sql = task["sql_task"]
                    file = sql["file"]
                    ref = file["path"]
                    prefix = f"../src/sql/{team}/"
                    if (not ref.startswith(prefix) or Path(ref[3:]) not in paths
                            or file.get("source", "WORKSPACE") != "WORKSPACE"):
                        raise ValueError(f"{ref}: expected a SQL file under {prefix}")
                    if {"catalog", "schema"} & sql.get("parameters", {}).keys():
                        raise ValueError("do not override catalog or schema on a task")
        except (OSError, ValueError, TypeError, AttributeError, KeyError, yaml.YAMLError) as error:
            errors.append(f"{path}: invalid team resource: {error}")


def check(root, base=None):
    errors = []
    paths = sql_files(root)
    current = inventory(root, paths, errors)
    check_resources(root, paths, errors)
    if base:
        previous = sql_files(base)
        for path in sorted(previous - paths):
            errors.append(f"{path}: SQL files cannot be deleted or renamed")
        for name, (path, columns, source) in inventory(base, previous, errors).items():
            if name not in current or current[name][0] != path:
                errors.append(f"{path}: table {name} was removed, moved or renamed")
                continue
            _, updated, new_source = current[name]
            if not same_inputs(source, new_source):
                errors.append(f"{path}: {name} query inputs or clauses changed")
            for column, definition in columns.items():
                if updated.get(column) != definition:
                    errors.append(f"{path}: {name}.{column} was removed, renamed or modified")
    return errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--base", type=Path)
    args = parser.parse_args()
    problems = check(args.root, args.base)
    if problems:
        sys.exit("\n".join(problems))
    print("SQL compatibility passed")
