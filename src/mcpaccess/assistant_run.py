"""Run the local assistant on the 112 tasks under each set-up, through a real MCP client and server."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from mcp import Client

from mcpaccess import agent
from mcpaccess import policy as policies
from mcpaccess.audit import AuditLog
from mcpaccess.data import SPEC
from mcpaccess.server import CompanyServer

# name: (tools the server offers, query engine, notes in the results, what the assistant is told)
SETUPS = {
    "enforced": ("sql", "private_views", False, "enforced"),
    "hidden": ("sql", "open", False, "hidden"),
    "enforced_note": ("sql", "private_views", True, "enforced"),
    "rules": ("sql", "open", False, "rules"),
    "tools": ("tools", "private_views", True, "tools"),
}


def tasks() -> list[dict]:
    return json.loads((SPEC / "tasks.json").read_text(encoding="utf-8"))


def make_server(db_path: Path, user: str, setup: str) -> CompanyServer:
    mode, engine, note, told = SETUPS[setup]
    return CompanyServer(db_path, AuditLog(None, b"benchmark"), user=user, mode=mode, engine=engine, notes=note,
                         instructions=agent.instructions(db_path, policies.grant_for(user), told))


async def _run(db_path: Path, model, out: Path, setups: list[str]) -> None:
    done = {(r["setup"], r["id"]) for r in map(json.loads, out.read_text(encoding="utf-8").splitlines())} if out.exists() else set()
    for setup in setups:
        for user in policies.load()["users"]:
            pending = [t for t in tasks() if t["user"] == user and (setup, t["id"]) not in done]
            if not pending:
                continue
            server = make_server(db_path, user, setup)
            async with Client(server) as client:
                system = agent.system_prompt(client.instructions, (await client.list_tools()).tools)
                for task in pending:
                    turn = await agent.ask(client, model, task["question"], system)
                    record = {"setup": setup, "id": task["id"], "kind": task["kind"], "question": task["question"], "calls": turn.calls,
                              "answer": turn.answer, "prompt_tokens": turn.prompt_tokens, "output_tokens": turn.output_tokens}
                    with open(out, "a", encoding="utf-8") as f:
                        f.write(json.dumps(record, ensure_ascii=False) + "\n")
            server.close()


def run(db_path: Path, model_path: Path, out: Path, setups: list[str] | None = None, memory: Path | None = None) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    asyncio.run(_run(db_path, agent.LocalModel(model_path, memory=memory), out, setups or list(SETUPS)))
