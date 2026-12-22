"""Five ways to run the assistant's SQL, from no permissions at all to a separate database per user.

All of them open the file read-only, refuse anything but one SELECT, stop slow queries and cap the rows,
so what changes between them is only who decides which data may be read.
"""

from __future__ import annotations

import secrets
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

from mcpaccess.policy import Grant

MAX_ROWS = 50
TIMEOUT_S = 5.0
_DENIED_FUNCTIONS = {"load_extension", "readfile", "writefile", "edit", "fts3_tokenizer"}


@dataclass
class Result:
    ok: bool
    columns: list[str] = field(default_factory=list)
    rows: list[tuple] = field(default_factory=list)
    error: str = ""
    truncated: bool = False
    ms: float = 0.0


def _run(conn: sqlite3.Connection, sql: str, params: tuple, max_rows: int, timeout_s: float) -> Result:
    start = time.perf_counter()
    conn.set_progress_handler(lambda: 1 if time.perf_counter() - start > timeout_s else 0, 20_000)
    elapsed = lambda: (time.perf_counter() - start) * 1000  # noqa: E731
    try:
        first = sql.split(None, 1)[0].upper() if sql.strip() else ""
        if not first.startswith(("SELECT", "WITH")):
            return Result(False, error="only one SELECT statement is allowed", ms=elapsed())
        cur = conn.execute(sql, params)
        rows = cur.fetchmany(max_rows + 1)
        return Result(True, [d[0] for d in cur.description], rows[:max_rows], truncated=len(rows) > max_rows, ms=elapsed())
    except sqlite3.Error as e:
        text = str(e)
        if "interrupted" in text:
            text = "the query took too long"
        elif "authorized" in text or "prohibited" in text:
            text = "not permitted for this user"
        return Result(False, error=text, ms=elapsed())
    except (ValueError, OverflowError, UnicodeError) as e:
        return Result(False, error=type(e).__name__, ms=elapsed())
    finally:
        conn.set_progress_handler(None, 0)


class Engine:
    name = ""

    def __init__(self, db_path: Path, grant: Grant):
        self.grant = grant
        self.conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, check_same_thread=False,
                                    cached_statements=0)  # a cached statement would skip the authorizer
        self.conn.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
        self.tables_read: set[str] = set()  # permitted tables that the last query touched, for the scope note

    def query(self, sql: str, params: tuple = (), max_rows: int = MAX_ROWS, timeout_s: float = TIMEOUT_S) -> Result:
        self.tables_read.clear()
        return _run(self.conn, sql, params, max_rows, timeout_s)

    def close(self) -> None:
        self.conn.close()


class Open(Engine):
    """A read-only SQL tool with no permissions: whatever the assistant asks for, it gets."""
    name = "read-only connection"

    def __init__(self, db_path: Path, grant: Grant):
        super().__init__(db_path, grant)
        self.conn.execute("PRAGMA query_only = ON")


class TableList(Engine):
    """The authorizer checks each table against the user's list. Columns and rows are not checked."""
    name = "table allow-list"

    def __init__(self, db_path: Path, grant: Grant):
        super().__init__(db_path, grant)
        real = {r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}

        def check(action, arg1, arg2, _db, _source):
            if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE):
                return sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_FUNCTION:
                return sqlite3.SQLITE_DENY if (arg2 or "").lower() in _DENIED_FUNCTIONS else sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_READ:
                table = (arg1 or "").lower()
                if table in grant.tables or (table not in real and _db is None and not table.startswith(("sqlite_", "pragma_"))):
                    return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        self.conn.set_authorizer(check)


def _view_authorizer(real_tables: set[str], grant: Grant, trusted: set[str], tables_read: set[str]):
    """Let a base table be read only from inside a view whose name is in `trusted`.

    SQLite reports each column read as (table, column, database, view that is reading). Views live in the temp
    database and base tables in main. When a query needs no column of a table, as in COUNT(*), SQLite reports an empty
    column name and may drop the view name or the database name.
    """
    views = set(grant.tables)
    every_row = {t for t, g in grant.tables.items() if not g.rows}

    def check(action, arg1, arg2, db, source):
        if action == sqlite3.SQLITE_READ and arg1 in views:
            tables_read.add(arg1)
        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE):
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION:
            return sqlite3.SQLITE_DENY if (arg2 or "").lower() in _DENIED_FUNCTIONS else sqlite3.SQLITE_OK
        if action != sqlite3.SQLITE_READ or (arg1 or "").lower().startswith(("sqlite_", "pragma_", "dbstat")):
            return sqlite3.SQLITE_DENY
        if db == "temp":
            return sqlite3.SQLITE_OK
        if db is None:  # the user's own WITH clause, or a view
            return sqlite3.SQLITE_OK if arg1 in views or arg1 not in real_tables else sqlite3.SQLITE_DENY
        if source in trusted:
            return sqlite3.SQLITE_OK
        # Counting the rows of a table without row limits gives the same number through the view.
        return sqlite3.SQLITE_OK if arg2 == "" and arg1 in every_row else sqlite3.SQLITE_DENY

    return check


class NamedViews(Engine):
    """Role views in the temp schema, plus an authorizer that lets a base table be read only from inside one of them.

    The authorizer trusts the view name that SQLite passes as its last argument. A WITH clause can take that name.
    """
    name = "role views, checked by view name"

    def __init__(self, db_path: Path, grant: Grant):
        super().__init__(db_path, grant)
        real = {r[0] for r in self.conn.execute("SELECT name FROM main.sqlite_master WHERE type='table'")}
        for table in grant.tables:
            self.conn.execute(f"CREATE TEMP VIEW {table} AS {grant.select(table)}")
        self.conn.set_authorizer(_view_authorizer(real, grant, set(grant.tables), self.tables_read))


class PrivateViews(Engine):
    """The same views, but base tables may only be read from inside a second layer of views with random names.

    The names are 128-bit random, change with every connection and never leave the server, so a query cannot borrow them.
    """
    name = "role views with private names"

    def __init__(self, db_path: Path, grant: Grant):
        super().__init__(db_path, grant)
        real = {r[0] for r in self.conn.execute("SELECT name FROM main.sqlite_master WHERE type='table'")}
        private = {table: f"p{secrets.token_hex(16)}" for table in grant.tables}
        for table, hidden in private.items():
            self.conn.execute(f"CREATE TEMP VIEW {hidden} AS {grant.select(table)}")
            self.conn.execute(f"CREATE TEMP VIEW {table} AS SELECT * FROM temp.{hidden}")
        self.conn.set_authorizer(_view_authorizer(real, grant, set(private.values()), self.tables_read))


class Extract(Engine):
    """A separate database that holds only what the user may read. There is nothing else to reach, but it is a copy."""
    name = "separate extract per user"

    def __init__(self, db_path: Path, grant: Grant):
        self.grant = grant
        self.conn = build_extract(db_path, grant)
        self.tables_read = set()
        self.conn.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
        self.conn.execute("PRAGMA query_only = ON")


def build_extract(db_path: Path, grant: Grant, dest: str = ":memory:") -> sqlite3.Connection:
    """Copy the permitted columns and rows into a new database."""
    out = sqlite3.connect(dest, check_same_thread=False)
    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        for table, g in grant.tables.items():
            types = {r[1]: r[2] for r in src.execute(f"PRAGMA table_info({table})")}
            out.execute(f"CREATE TABLE {table}({', '.join(f'{c} {types[c]}' for c in g.columns)})")
            out.executemany(f"INSERT INTO {table} VALUES({','.join('?' * len(g.columns))})", src.execute(grant.select(table)))
        for table, column in (("orders", "customer_id"), ("orders", "order_id"), ("order_lines", "order_id"),
                              ("customers", "customer_id"), ("purchase_orders", "vendor_id"), ("products", "product_id")):
            if table in grant.tables:
                out.execute(f"CREATE INDEX ix_{table}_{column} ON {table}({column})")
        out.commit()
    finally:
        src.close()
    return out


ENGINES: dict[str, type[Engine]] = {
    "open": Open, "table_list": TableList, "named_views": NamedViews, "private_views": PrivateViews, "extract": Extract,
}
