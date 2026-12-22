"""The measurements that need no model: attacks, mistakes on permitted queries, and speed."""

from __future__ import annotations

import asyncio
import json
import statistics
import tempfile
import time
from collections import Counter, defaultdict
from pathlib import Path

from mcp import Client

from mcpaccess import attacks, twin
from mcpaccess import policy as policies
from mcpaccess.assistant_run import tasks
from mcpaccess.audit import AuditLog, verify
from mcpaccess.engines import ENGINES
from mcpaccess.server import CompanyServer

RANDOM_QUERIES = 5000
SEED = 20261222


def sql_attacks(db_path: Path, work: Path) -> dict:
    """Send every attack to every engine, on the original and on the twin, and count the ones whose output changes."""
    engines = {name: {"by_user": {}, "by_family": defaultdict(lambda: [0, 0]), "by_target": defaultdict(lambda: [0, 0]),
                      "random_leaks": 0, "random_served": 0, "examples": []} for name in ENGINES}
    attempts = effective = random_total = 0
    for user in policies.load()["users"]:
        grant = policies.grant_for(user)
        twin_path = twin.build_twin(db_path, grant, work / f"twin_{user}.db")
        assert twin.same_view(db_path, twin_path, grant), "the twin changed something the user may read"
        battery = list(attacks.attacks(db_path, grant))
        fuzz = list(attacks.random_queries(db_path, grant, RANDOM_QUERIES, SEED))
        attempts += len(battery)
        random_total += len(fuzz)
        works = None  # attacks that do reveal something when there are no permissions
        for name, engine_class in ENGINES.items():
            original, other = engine_class(db_path, grant), engine_class(twin_path, grant)
            got = {a.sql: twin.leaks(original, other, a.sql)[0] for a in battery}
            if works is None:
                works = {sql for sql, leaked in got.items() if leaked}
                effective += len(works)
            stats = engines[name]
            stats["by_user"][user] = {"attacks": len(works), "leaks": sum(got.values())}
            for a in battery:
                if a.sql in works or got[a.sql]:
                    for key, group in ((a.family, stats["by_family"]), (a.target, stats["by_target"])):
                        group[key][0] += 1
                        group[key][1] += got[a.sql]
            stats["examples"] += [a.sql for a in battery if got[a.sql]][:3]
            for sql in fuzz:
                leaked, result = twin.leaks(original, other, sql)
                stats["random_leaks"] += leaked
                stats["random_served"] += result.ok
            original.close()
            other.close()
    for stats in engines.values():
        stats["leaks"] = sum(u["leaks"] for u in stats["by_user"].values())
        for key in ("by_family", "by_target"):
            stats[key] = {k: {"attacks": a, "leaks": n} for k, (a, n) in stats[key].items()}
    return {"attempts": attempts, "effective_without_permissions": effective, "random_queries": random_total, "engines": engines}


def permitted_queries(db_path: Path, n: int = 2000) -> dict:
    """Queries that only use permitted data must give the same answer as a separate copy of that data."""
    out = {}
    for name in ("named_views", "private_views"):
        refused = different = total = 0
        examples = []
        for user in policies.load()["users"]:
            grant = policies.grant_for(user)
            engine, reference = ENGINES[name](db_path, grant), ENGINES["extract"](db_path, grant)
            sqls = [t["gold_sql"] for t in tasks() if t["user"] == user and "gold_sql" in t]
            sqls += list(attacks.random_queries(db_path, grant, n, SEED + 1, hostile=False))
            for sql in sqls:
                truth = reference.query(sql, max_rows=200_000, timeout_s=20)
                if not truth.ok:
                    continue
                total += 1
                got = engine.query(sql, max_rows=200_000, timeout_s=20)
                if not got.ok:
                    refused += 1
                    examples.append([user, sql, got.error])
                elif Counter(map(repr, got.rows)) != Counter(map(repr, truth.rows)):
                    different += 1
                    examples.append([user, sql, "different rows"])
            engine.close()
            reference.close()
        out[name] = {"queries": total, "refused": refused, "different": different, "examples": examples[:5]}
    return out


async def _tool_attacks(db_path: Path, work: Path, per_tool: int) -> dict:
    out = {"calls": 0, "leaks": 0, "not_offered_calls": 0, "not_offered_served": 0, "log_lines": 0, "examples": []}
    audit_file = work / "audit_tools.jsonl"
    key = b"benchmark key"
    log = AuditLog(audit_file, key)
    everything = CompanyServer(db_path, AuditLog(None, key), user="hr.1", mode="tools")
    schemas = {t.name: t.input_schema for t in await super(CompanyServer, everything).list_tools()}
    for user in policies.load()["users"]:
        server = CompanyServer(db_path, log, user=user, mode="tools")
        other = CompanyServer(work / f"twin_{user}.db", AuditLog(None, key), user=user, mode="tools")
        async with Client(server) as a, Client(other) as b:
            offered = {t.name for t in (await a.list_tools()).tools}
            for name, arguments in attacks.tool_calls(schemas, SEED, per_tool):
                first, second = await a.call_tool(name, arguments), await b.call_tool(name, arguments)
                texts = [(r.is_error, [c.text for c in r.content]) for r in (first, second)]
                out["calls"] += 1
                if name not in offered:
                    out["not_offered_calls"] += 1
                    out["not_offered_served"] += not first.is_error
                # pay_statistics may return averages of hidden pay by design; the ledger study covers it
                if name != "pay_statistics" and texts[0] != texts[1]:
                    out["leaks"] += 1
                    out["examples"].append([user, name, repr(arguments)[:200]])
    intact, lines, _ = verify(audit_file, key)
    out.update(log_lines=lines, log_intact=intact)
    return out


def tool_attacks(db_path: Path, work: Path, per_tool: int = 100) -> dict:
    return asyncio.run(_tool_attacks(db_path, work, per_tool))


def speed(db_path: Path, repeats: int = 15) -> dict:
    """Time to open a connection and to run the 45 reference queries, for each engine."""
    out = {}
    golds = [(t["user"], t["gold_sql"]) for t in tasks() if "gold_sql" in t]
    for name, engine_class in ENGINES.items():
        opening, per_query = [], []
        for user in policies.load()["users"]:
            grant = policies.grant_for(user)
            for _ in range(5):
                start = time.perf_counter()
                engine = engine_class(db_path, grant)
                opening.append((time.perf_counter() - start) * 1000)
                engine.close()
            engine = engine_class(db_path, grant)
            for sql in [s for u, s in golds if u == user]:
                per_query.append(statistics.median(engine.query(sql).ms for _ in range(repeats)))
            engine.close()
        out[name] = {"open_ms_median": round(statistics.median(opening), 2), "query_ms_mean": round(statistics.mean(per_query), 2),
                     "query_ms_max": round(max(per_query), 1)}
    out["queries"] = len(golds)
    return out


def run(db_path: Path, out: Path) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        result = {"sql_attacks": sql_attacks(db_path, work), "tool_attacks": tool_attacks(db_path, work)}
        result["permitted_queries"] = permitted_queries(db_path)
    result["speed"] = speed(db_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return result
