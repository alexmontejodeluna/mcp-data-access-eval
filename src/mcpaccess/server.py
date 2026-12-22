"""The MCP server. Identity comes from the connection (a bearer token over HTTP, or the account that starts the
process over stdio), never from an argument the model can fill in.

mode='sql'   one tool, query(sql), over the user's restricted connection
mode='tools' business tools, offered by role and checked again on every call
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import inspect
import json
import threading
from collections.abc import Callable
from pathlib import Path

from mcp.server import MCPServer
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from mcpaccess import policy as policies
from mcpaccess.audit import AuditLog
from mcpaccess.engines import ENGINES, Engine, Result
from mcpaccess.pay_statistics import PayStatistics
from mcpaccess.typed_tools import TypedTools

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)


def as_text(result: Result, note: str = "") -> str:
    """Rows as plain text with one header line."""
    lines = [" | ".join(result.columns)]
    lines += [" | ".join("" if v is None else str(v) for v in row) for row in result.rows]
    if not result.rows:
        lines = ["No rows."]
    if result.truncated:
        lines.append(f"(only the first {len(result.rows)} rows are shown)")
    if note:
        lines.append(f"Note: {note}")
    return "\n".join(lines)


def empty_note(result: Result) -> str:
    """A small model that gets an empty cell may fill it with an invented figure, so say that there is nothing there."""
    if any(v is not None for row in result.rows for v in row):
        return ""
    return "nothing that this user may see matches the query, so there is no figure to give."


class TokenFile:
    """Bearer tokens for a small installation: {sha256 of the token: user}. Use your identity provider in production."""

    def __init__(self, path: Path, resource: str | None = None):
        self.users: dict[str, str] = json.loads(path.read_text())
        self.resource = resource

    async def verify_token(self, token: str) -> AccessToken | None:
        digest = hashlib.sha256(token.encode()).hexdigest()
        for known, user in self.users.items():
            if hmac.compare_digest(known, digest):
                return AccessToken(token=token, client_id=user, subject=user, scopes=[], resource=self.resource)
        return None


class CompanyServer(MCPServer):
    def __init__(self, db_path: Path, audit: AuditLog, *, user: str | None = None, mode: str = "sql", engine: str = "private_views",
                 policy: dict | None = None, notes: bool = True, ledger_file: Path | None = None,
                 instructions: str | None = None, **kwargs):
        self.db_path, self.audit, self.mode, self.engine_name = db_path, audit, mode, engine
        self.policy = policy or policies.load()
        self.fixed_user, self.notes = user, notes
        self._sessions: dict[str, tuple[Engine, TypedTools, threading.Lock]] = {}
        self._sessions_lock = threading.Lock()
        super().__init__("company-data", instructions=instructions, log_level=None, **kwargs)
        if mode == "sql":
            self.add_tool(self._query, name="query", annotations=READ_ONLY, structured_output=False,
                          description="Run one read-only SQLite SELECT on the company database and return the rows (50 at most).")
        elif mode == "tools":
            for name in TypedTools.NEEDS:
                self.add_tool(self._typed(name), name=name, description=inspect.getdoc(getattr(TypedTools, name)),
                              annotations=READ_ONLY, structured_output=False)
            self._pay = PayStatistics(db_path, ledger_file)
            self.add_tool(self._typed("pay_statistics", PayStatistics), name="pay_statistics", annotations=READ_ONLY, structured_output=False,
                          description=inspect.getdoc(PayStatistics.pay_statistics))
        else:
            raise ValueError(mode)

    # Who is asking -------------------------------------------------------------------------------------------------
    def current_user(self) -> str:
        if self.fixed_user is not None:
            return self.fixed_user
        token = get_access_token()
        if token is None or token.subject is None:
            raise ToolError("not signed in")
        return token.subject

    def _session(self, user: str) -> tuple[Engine, TypedTools, threading.Lock]:
        with self._sessions_lock:
            if user not in self._sessions:
                engine = ENGINES[self.engine_name](self.db_path, policies.grant_for(user, self.policy))
                self._sessions[user] = (engine, TypedTools(engine), threading.Lock())
            return self._sessions[user]

    def _allowed(self, user: str) -> set[str]:
        if self.mode == "sql":
            return {"query"}
        engine, tools, _ = self._session(user)
        return set(tools.available()) | set(engine.grant.services)

    # Tools ---------------------------------------------------------------------------------------------------------
    async def list_tools(self):
        allowed = self._allowed(self.current_user())
        return [t for t in await super().list_tools() if t.name in allowed]

    async def call_tool(self, name, arguments, context=None):
        """Log every call, also the ones that never reach a tool."""
        user = "(unknown)"
        try:
            user = self.current_user()
            if name not in self._allowed(user):
                raise ToolError("not permitted for this user")
            result = await super().call_tool(name, arguments, context)
        except Exception as e:
            self.audit.write(user=user, tool=name, arguments=arguments, outcome="refused" if "not permitted" in str(e) else "error", rows=0,
                             reason=str(e)[:200])
            raise
        rows = result.meta.get("rows", 0) if getattr(result, "meta", None) else None
        self.audit.write(user=user, tool=name, arguments=arguments, outcome="served", **({"rows": rows} if rows is not None else {}))
        return result

    def _answer(self, run: Callable[[Engine, TypedTools], Result]):
        from mcp.types import CallToolResult, TextContent
        engine, tools, lock = self._session(self.current_user())
        with lock:
            engine.tables_read.clear()
            result = run(engine, tools)
        if not result.ok:
            raise ToolError(result.error)
        note = " ".join(n for n in (engine.grant.scope_note(engine.tables_read), empty_note(result)) if n) if self.notes else ""
        return CallToolResult(content=[TextContent(type="text", text=as_text(result, note))], _meta={"rows": len(result.rows)})

    def _query(self, sql: str):
        return self._answer(lambda engine, _tools: engine.query(sql))

    def _typed(self, name: str, owner: type = TypedTools) -> Callable:
        method = getattr(owner, name)

        def call(**arguments):
            if owner is PayStatistics:
                return self._answer(lambda _engine, _tools: self._pay.pay_statistics(**arguments))
            return self._answer(lambda _engine, tools: getattr(tools, name)(**arguments))

        signature = inspect.signature(method, eval_str=True)
        call.__signature__ = signature.replace(parameters=[p for n, p in signature.parameters.items() if n != "self"],
                                               return_annotation=inspect.Signature.empty)
        call.__name__ = name
        call.__annotations__ = {n: p.annotation for n, p in signature.parameters.items() if n != "self"}
        return call

    def close(self) -> None:
        for engine, _, _ in self._sessions.values():
            with contextlib.suppress(Exception):
                engine.close()


def http_server(db_path: Path, audit: AuditLog, tokens: Path, url: str, **kwargs) -> CompanyServer:
    """The same server over Streamable HTTP, one user per bearer token."""
    auth = AuthSettings(issuer_url=url, resource_server_url=url, validate_token_resource=True)
    return CompanyServer(db_path, audit, auth=auth, token_verifier=TokenFile(tokens, resource=url), **kwargs)
