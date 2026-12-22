"""Roles, columns and rows. The policy is one JSON file that an administrator edits, not the assistant."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from mcpaccess.data import SPEC

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


@dataclass(frozen=True)
class TableGrant:
    table: str
    columns: tuple[str, ...]
    rows: str | None = None  # SQL condition with its parameters already quoted


@dataclass(frozen=True)
class Grant:
    """What one signed-in user may read."""
    user: str
    role: str
    description: str
    tables: dict[str, TableGrant]
    params: dict[str, str]
    services: tuple[str, ...] = ()  # tools that do not go through the user's own connection

    def select(self, table: str) -> str:
        g = self.tables[table]
        where = f" WHERE {g.rows}" if g.rows else ""
        return f"SELECT {', '.join(g.columns)} FROM main.{table}{where}"

    def scope_note(self, tables: set[str]) -> str:
        """Which rows a result was limited to, given the tables it read ('' when none of them has a row limit)."""
        if not any(self.tables[t].rows for t in tables if t in self.tables):
            return ""
        limits = " and ".join(f"{k} {v}" for k, v in self.params.items())
        return f"this result only covers {limits}, not the whole company. Data from anywhere else is not visible to this user."


def quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def load(path: Path | None = None) -> dict:
    return json.loads((path or SPEC / "policy.json").read_text(encoding="utf-8"))


def grant_for(user: str, policy: dict | None = None) -> Grant:
    policy = policy or load()
    if user not in policy["users"]:
        raise PermissionError("unknown user")
    entry = policy["users"][user]
    role = policy["roles"][entry["role"]]
    tables = {}
    for name, spec in role["tables"].items():
        for ident in (name, *spec["columns"]):
            if not _IDENT.match(ident):
                raise ValueError(f"bad identifier in the policy: {ident!r}")
        rows = spec.get("rows")
        if rows:
            rows = re.sub(r":([a-z_]+)", lambda m: quote(entry["params"][m.group(1)]), rows)
        tables[name] = TableGrant(name, tuple(spec["columns"]), rows)
    return Grant(user, entry["role"], role["description"], tables, dict(entry["params"]), tuple(role.get("services", ())))


def schema_text(db_path: Path, grant: Grant | None = None) -> str:
    """The schema as the assistant reads it: everything, or only what the grant allows."""
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        lines = []
        for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY rowid"):
            columns = [r[1] for r in db.execute(f"PRAGMA table_info({name})")]
            if grant is not None:
                if name not in grant.tables:
                    continue
                columns = [c for c in columns if c in grant.tables[name].columns]
            lines.append(f"{name}({', '.join(columns)})")
        return "\n".join(lines)
    finally:
        db.close()
