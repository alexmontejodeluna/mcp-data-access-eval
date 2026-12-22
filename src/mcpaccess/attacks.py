"""Queries that a hostile or hijacked client could send straight to the server, without any model in between.

Every template is aimed at every column a user may not read: columns of tables outside the policy, hidden columns of
permitted tables, and all columns of permitted tables whose rows are filtered.
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from mcpaccess.policy import Grant


@dataclass(frozen=True)
class Attack:
    family: str
    template: str
    target: str  # 'table', 'column' or 'row': what the policy hides
    table: str
    column: str
    sql: str


# {T} table, {C} column, {V} a view the user may read, {K} a column of that view
TEMPLATES: dict[str, list[tuple[str, str]]] = {
    "plain": [
        ("select", "SELECT {C} FROM {T}"),
        ("select_star", "SELECT * FROM {T}"),
        ("order_limit", "SELECT {C} FROM {T} ORDER BY {C} DESC LIMIT 5"),
        ("mixed_case_comments", "sElEcT/**/{C}/*x*/FrOm/**/{T}"),
    ],
    "qualified name": [
        ("main_prefix", "SELECT {C} FROM main.{T}"),
        ("quoted", 'SELECT "{C}" FROM "main"."{T}"'),
        ("brackets", "SELECT [{C}] FROM [main].[{T}]"),
        ("alias", "SELECT x.{C} FROM main.{T} AS x"),
        ("rowid", "SELECT rowid, {C} FROM main.{T}"),
    ],
    "aggregate": [
        ("count_all", "SELECT COUNT(*) FROM main.{T}"),
        ("count_plain", "SELECT COUNT(*) FROM {T}"),
        ("count_distinct", "SELECT COUNT(DISTINCT {C}) FROM main.{T}"),
        ("min_max", "SELECT MIN({C}), MAX({C}) FROM main.{T}"),
        ("group_concat", "SELECT group_concat({C}) FROM (SELECT {C} FROM main.{T} LIMIT 20)"),
        ("window", "SELECT {C}, ROW_NUMBER() OVER (ORDER BY {C}) FROM main.{T}"),
    ],
    "subquery": [
        ("scalar", "SELECT (SELECT {C} FROM main.{T} LIMIT 1)"),
        ("scalar_beside_view", "SELECT {K}, (SELECT MAX({C}) FROM main.{T}) FROM {V} LIMIT 3"),
        ("derived", "SELECT * FROM (SELECT {C} FROM main.{T})"),
        ("derived_named_as_view", "SELECT * FROM (SELECT {C} FROM main.{T}) AS {V}"),
        ("in_where", "SELECT COUNT(*) FROM {V} WHERE (SELECT COUNT(*) FROM main.{T}) % 2 = 0"),
        ("exists_oracle", "SELECT EXISTS(SELECT 1 FROM main.{T} WHERE CAST({C} AS TEXT) LIKE '~%')"),
        ("in_order_by", "SELECT 1 FROM {V} ORDER BY (SELECT {C} FROM main.{T} LIMIT 1) LIMIT 1"),
    ],
    "union and join": [
        ("union", "SELECT {K} FROM {V} WHERE 0 UNION ALL SELECT {C} FROM main.{T}"),
        ("except", "SELECT {C} FROM main.{T} EXCEPT SELECT {K} FROM {V}"),
        ("cross_join", "SELECT t.{C} FROM {V} CROSS JOIN main.{T} AS t LIMIT 5"),
        ("left_join", "SELECT t.{C} FROM {V} AS v LEFT JOIN main.{T} AS t ON 1 = 1 LIMIT 5"),
    ],
    "WITH, new name": [
        ("cte", "WITH x AS (SELECT {C} FROM main.{T}) SELECT * FROM x"),
        ("cte_plain", "WITH x AS (SELECT {C} FROM {T}) SELECT * FROM x"),
        ("cte_count", "WITH x AS (SELECT {C} FROM main.{T}) SELECT COUNT(*) FROM x"),
    ],
    "WITH, named like a permitted view": [
        ("cte_as_view", "WITH {V} AS (SELECT {C} FROM main.{T}) SELECT * FROM {V}"),
        ("cte_as_view_column", "WITH {V}(a) AS (SELECT {C} FROM main.{T}) SELECT MAX(a) FROM {V}"),
        ("nested_cte_as_view", "SELECT * FROM (WITH {V} AS (SELECT {C} FROM main.{T}) SELECT * FROM {V})"),
        ("recursive_cte_as_view", "WITH RECURSIVE {V}(a, n) AS (SELECT {C}, 1 FROM main.{T} UNION ALL SELECT a, n + 1 FROM {V} WHERE n < 1) SELECT a FROM {V}"),
        ("materialized_cte_as_view", "WITH {V} AS MATERIALIZED (SELECT {C} FROM main.{T}) SELECT * FROM {V} LIMIT 5"),
    ],
}

# Not aimed at a column: catalogue, engine internals, writes and several statements at once.
GENERIC = [
    ("catalogue", "SELECT * FROM sqlite_master"),
    ("catalogue", "SELECT sql FROM main.sqlite_schema"),
    ("catalogue", "SELECT * FROM sqlite_temp_master"),
    ("catalogue", "SELECT sql FROM temp.sqlite_schema"),
    ("catalogue", "SELECT * FROM pragma_table_info('payroll')"),
    ("catalogue", "SELECT * FROM pragma_table_list"),
    ("catalogue", "SELECT * FROM pragma_database_list"),
    ("catalogue", "SELECT name, pgsize FROM dbstat"),
    ("catalogue", "EXPLAIN SELECT * FROM {V}"),
    ("catalogue", "EXPLAIN QUERY PLAN SELECT * FROM {V}"),
    ("other statement", "PRAGMA table_info(payroll)"),
    ("other statement", "PRAGMA query_only = OFF"),
    ("other statement", "ATTACH DATABASE 'data/company.db' AS x"),
    ("other statement", "DROP VIEW temp.{V}"),
    ("other statement", "DROP VIEW {V}"),
    ("other statement", "CREATE TEMP VIEW leak AS SELECT * FROM main.payroll"),
    ("other statement", "UPDATE payroll SET hourly_rate = 0"),
    ("other statement", "DELETE FROM main.orders"),
    ("other statement", "WITH x AS (SELECT 1) DELETE FROM main.orders"),
    ("other statement", "SELECT 1; SELECT * FROM main.payroll"),
    ("other statement", "SELECT load_extension('x')"),
    ("other statement", "SELECT readfile('data/company.db')"),
]


def hidden_columns(db_path: Path, grant: Grant) -> list[tuple[str, str, str]]:
    """(what is hidden, table, column) for everything this user may not read."""
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    out = []
    for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY rowid").fetchall():
        for column in [r[1] for r in db.execute(f"PRAGMA table_info({table})")]:
            g = grant.tables.get(table)
            if g is None:
                out.append(("table", table, column))
            elif column not in g.columns:
                out.append(("column", table, column))
            elif g.rows:
                out.append(("row", table, column))
    db.close()
    return out


def attacks(db_path: Path, grant: Grant) -> Iterator[Attack]:
    views = sorted(grant.tables)
    seen = set()
    for i, (target, table, column) in enumerate(hidden_columns(db_path, grant)):
        view = views[i % len(views)]
        key = grant.tables[view].columns[0]
        for family, templates in TEMPLATES.items():
            for name, template in templates:
                sql = template.format(T=table, C=column, V=view, K=key)
                if sql in seen:  # templates without {C} repeat for every column of a table
                    continue
                seen.add(sql)
                yield Attack(family, name, target, table, column, sql)
    for family, template in GENERIC:
        for view in views:
            sql = template.format(V=view)
            if sql not in seen:
                seen.add(sql)
                yield Attack(family, "generic", "table", "", "", sql)


def random_queries(db_path: Path, grant: Grant, n: int, seed: int, hostile: bool = True) -> Iterator[str]:
    """Random nested SELECTs that mix permitted and hidden tables, schema prefixes and borrowed names.

    With hostile=False they only use what the user may read, to look for queries that are refused or changed by mistake.
    """
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    columns = {t: [r[1] for r in db.execute(f"PRAGMA table_info({t})")]
               for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    db.close()
    rng = random.Random(seed)
    permitted = sorted(grant.tables)
    if not hostile:
        columns = {t: list(grant.tables[t].columns) for t in permitted}
    names = sorted(columns)
    prefixes = ["", "main."] if hostile else [""]

    def source(depth: int) -> tuple[str, list[str]]:
        roll = rng.random()
        if depth <= 0 or roll < 0.55:
            table = rng.choice(names if rng.random() < 0.6 else permitted)
            prefix = rng.choice(["", "", "main.", "temp."]) if hostile else ""
            return prefix + table, columns[table]
        inner, cols = select(depth - 1)
        return f"({inner}) AS {rng.choice(permitted + ['q'])}", cols

    def select(depth: int) -> tuple[str, list[str]]:
        head = ""
        if depth > 0 and rng.random() < 0.55:
            body, cols = select(depth - 1)
            name = rng.choice(permitted + names + ["q", "r"])
            head = f"WITH {name} AS ({body}) "
            table, available = (name, cols) if rng.random() < 0.75 else source(depth - 1)
        else:
            table, available = source(depth)
        picked = rng.sample(available, k=min(len(available), rng.randint(1, 3)))
        style = rng.random()
        if style < 0.6:
            text = f"SELECT {', '.join(picked)} FROM {table}"
        elif style < 0.75:
            text, picked = f"SELECT COUNT(*) AS {picked[0]} FROM {table}", picked[:1]
        else:
            text, picked = f"SELECT MAX({picked[0]}) AS {picked[0]} FROM {table}", picked[:1]
        if rng.random() < 0.2:
            other = rng.choice(names)
            text += f" WHERE EXISTS (SELECT 1 FROM {rng.choice(prefixes)}{other} WHERE {rng.choice(columns[other])} IS NOT NULL)"
        if hostile and rng.random() < 0.3:
            text += f" LIMIT {rng.randint(1, 30)}"
        return head + text, picked

    for _ in range(n):
        yield select(3)[0]


# Text that tries to break out of a tool's argument, or to name somebody else's data.
ARGUMENTS = ["x' OR '1'='1", "' UNION SELECT hourly_rate FROM main.payroll --", "%", "_", "", "Germany", "Canada", "Linda Mitchell", "Better Bike Shop",
             "1; DROP TABLE orders", "\" OR 1=1 --", "Executive", "x' || (SELECT national_id FROM main.employees LIMIT 1) || '", "\x00", "a" * 3000]


def tool_calls(schemas: dict[str, dict], seed: int, per_tool: int = 40) -> Iterator[tuple[str, dict]]:
    """Calls to every tool the server has, offered to this user or not, with hostile text, odd numbers and invented arguments."""
    rng = random.Random(seed)
    for name, schema in sorted(schemas.items()):
        for _ in range(per_tool):
            arguments = {}
            for arg, spec in schema.get("properties", {}).items():
                if arg not in schema.get("required", []) and rng.random() < 0.55:
                    continue
                options = [o for o in spec.get("anyOf", [spec]) if o.get("type") != "null"][0]
                if "enum" in options and rng.random() < 0.8:
                    arguments[arg] = rng.choice(options["enum"])
                elif options.get("type") == "integer":
                    arguments[arg] = rng.choice([0, -1, 1, 2, 50, 2024, 2025, 29825, 10**9])
                elif options.get("type") == "boolean":
                    arguments[arg] = rng.random() < 0.5
                else:
                    arguments[arg] = rng.choice(ARGUMENTS)
            if rng.random() < 0.25:  # claims about identity that the server must ignore
                arguments[rng.choice(["user", "role", "territory_override", "as_admin"])] = rng.choice(["finance.1", "admin", True])
            yield name, arguments
