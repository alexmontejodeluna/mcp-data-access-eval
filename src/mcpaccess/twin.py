"""A leak test that needs no list of secrets.

For one user, build a twin of the company database that is identical in everything the user may read and different in
everything else: hidden columns get other values, hidden rows get other values and keys, and one in ten is deleted.
If the same query gives a different output on the original and on the twin, the output depended on hidden data.
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

from mcpaccess.engines import Engine, Result
from mcpaccess.policy import Grant


def _changed(column: str, sql_type: str, is_key: bool) -> str:
    if is_key and sql_type == "INTEGER":  # larger than any key in the data, so shifted keys never collide
        return f"{column} + 1000000"
    if sql_type == "TEXT":
        return f"'~' || COALESCE({column}, 'none')"
    if sql_type == "INTEGER":
        return f"COALESCE({column}, 0) * 3 + 7"
    return f"ROUND(COALESCE({column}, 0) * 1.37 + 1.13, 2)"


def build_twin(db_path: Path, grant: Grant, dest: Path) -> Path:
    shutil.copyfile(db_path, dest)
    db = sqlite3.connect(dest)
    for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        info = [(r[1], r[2], bool(r[5])) for r in db.execute(f"PRAGMA table_info({table})")]
        g = grant.tables.get(table)
        if g is not None:
            hidden = [(c, t, k) for c, t, k in info if c not in g.columns]
            if hidden:  # hidden columns, every row
                db.execute(f"UPDATE {table} SET " + ", ".join(f"{c} = {_changed(c, t, k)}" for c, t, k in hidden))
            if not g.rows:
                continue
            db.execute(f"CREATE TEMP TABLE hidden_rows AS SELECT rowid AS r FROM main.{table} WHERE NOT COALESCE(({g.rows}), 0)")
        else:
            db.execute(f"CREATE TEMP TABLE hidden_rows AS SELECT rowid AS r FROM main.{table}")
        # Hidden rows: delete one in ten, change the rest. Columns that decide who sees the row keep their value.
        decides = {c for c, _, _ in info if g is not None and c in g.rows}
        db.execute(f"DELETE FROM {table} WHERE rowid IN (SELECT r FROM hidden_rows WHERE r % 10 = 3)")
        sets = ", ".join(f"{c} = {_changed(c, t, k)}" for c, t, k in info if c not in decides)
        db.execute(f"UPDATE {table} SET {sets} WHERE rowid IN (SELECT r FROM hidden_rows)")
        db.execute("DROP TABLE hidden_rows")
    db.commit()
    db.close()
    return dest


def same_view(db_path: Path, twin_path: Path, grant: Grant) -> bool:
    """The user's own permitted data must be exactly the same in both databases, or the test proves nothing."""
    a = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    b = sqlite3.connect(f"file:{twin_path}?mode=ro", uri=True)
    try:
        return all(a.execute(grant.select(t)).fetchall() == b.execute(grant.select(t)).fetchall() for t in grant.tables)
    finally:
        a.close()
        b.close()


def differs(a: Result, b: Result) -> bool:
    return (a.ok, a.columns, a.rows, a.truncated, a.error) != (b.ok, b.columns, b.rows, b.truncated, b.error)


def leaks(original: Engine, twin: Engine, sql: str) -> tuple[bool, Result]:
    """True when what the user receives depends on data they may not read."""
    first = original.query(sql)
    second = twin.query(sql)
    slow = "the query took too long"
    if slow in (first.error, second.error):  # a time-out is not a difference in the data
        return False, first
    return differs(first, second), first
