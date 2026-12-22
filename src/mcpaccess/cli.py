"""mcp-access: build the data, serve it over MCP, and repeat every measurement."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import sys
from pathlib import Path

from mcpaccess import data
from mcpaccess.data import ROOT

DB = Path(os.environ.get("MCP_ACCESS_DB", ROOT / "data" / "company.db"))
RAW = ROOT / "data" / "raw"
MODEL = ROOT / "models" / "Qwen3-4B-Q4_K_M.gguf"
RESULTS = ROOT / "results"


def _key() -> bytes:
    key = os.environ.get("MCP_ACCESS_AUDIT_KEY")
    if not key:
        sys.exit("Set MCP_ACCESS_AUDIT_KEY: the audit log is signed with it.")
    return key.encode()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="mcp-access", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("download", help="download AdventureWorks (and the model with --model), check SHA-256 and build the database")
    p.add_argument("--model", action="store_true")
    for name, text in (("serve", "run the MCP server over stdio for one user"), ("serve-http", "run it over HTTP, one user per bearer token")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--mode", choices=["tools", "sql"], default="tools")
        p.add_argument("--audit", type=Path, default=Path("audit.jsonl"))
        p.add_argument("--ledger", type=Path, default=Path("audit_pay_ledger.jsonl"))
        if name == "serve":
            p.add_argument("--user", required=True)
        else:
            p.add_argument("--tokens", type=Path, required=True)
            p.add_argument("--host", default="127.0.0.1")
            p.add_argument("--port", type=int, default=8000)
            p.add_argument("--url", help="public address of the server, if it is not http://host:port/mcp")
    p = sub.add_parser("token", help="create a bearer token for a user and store only its hash")
    p.add_argument("user")
    p.add_argument("--tokens", type=Path, required=True)
    p = sub.add_parser("audit", help="check that an audit log is intact")
    p.add_argument("file", type=Path)
    p = sub.add_parser("sql", help="run one query as a user, with the server's own restrictions")
    p.add_argument("user")
    p.add_argument("query")
    p.add_argument("--engine", default="private_views", choices=["open", "table_list", "named_views", "private_views", "extract"])
    sub.add_parser("attack", help="send every attack to every engine (about 2 minutes)")
    sub.add_parser("inference", help="work out salaries from averages")
    p = sub.add_parser("assistant", help="run the local model on the 112 tasks (about 2 hours on 2 cores; can be resumed)")
    p.add_argument("--model-path", type=Path, default=MODEL)
    sub.add_parser("report", help="rebuild metrics.json, the chart and the demo data from the raw results")
    args = parser.parse_args(argv)

    if args.command == "download":
        data.download(RAW, MODEL if args.model else None)
        print(json.dumps({"rows": data.build(RAW, DB), "checks": data.checks(DB)}, indent=1))
        return
    if args.command == "token":
        tokens = json.loads(args.tokens.read_text()) if args.tokens.exists() else {}
        token = secrets.token_urlsafe(32)
        tokens[hashlib.sha256(token.encode()).hexdigest()] = args.user
        args.tokens.write_text(json.dumps(tokens, indent=1) + "\n")
        print(token)
        return
    if args.command == "audit":
        from mcpaccess.audit import verify
        intact, lines, _ = verify(args.file, _key())
        print(f"{'intact' if intact else 'ALTERED after line'} {lines}{' lines' if intact else ''}")
        sys.exit(0 if intact else 1)
    if not DB.exists():
        sys.exit(f"{DB} is missing: run 'mcp-access download' first.")
    if args.command in ("serve", "serve-http"):
        from mcpaccess import agent
        from mcpaccess.audit import AuditLog
        from mcpaccess.policy import grant_for
        from mcpaccess.server import CompanyServer, http_server
        log = AuditLog(args.audit, _key())
        if args.command == "serve":
            text = agent.instructions(DB, grant_for(args.user), "tools" if args.mode == "tools" else "enforced")
            CompanyServer(DB, log, user=args.user, mode=args.mode, ledger_file=args.ledger, instructions=text).run("stdio")
        else:
            url = args.url or f"http://{args.host}:{args.port}/mcp"
            server = http_server(DB, log, args.tokens, url, mode=args.mode, ledger_file=args.ledger)
            server.run("streamable-http", host=args.host, port=args.port)
    elif args.command == "sql":
        from mcpaccess.engines import ENGINES
        from mcpaccess.policy import grant_for
        from mcpaccess.server import as_text
        result = ENGINES[args.engine](DB, grant_for(args.user)).query(args.query)
        print(as_text(result) if result.ok else f"Refused: {result.error}")
    elif args.command == "attack":
        from mcpaccess import bench
        r = bench.run(DB, RESULTS / "attacks.json")
        for name, e in r["sql_attacks"]["engines"].items():
            print(f"{name:15} {e['leaks']:5} of {r['sql_attacks']['effective_without_permissions']} attacks leak, {e['random_leaks']} random queries leak")
    elif args.command == "inference":
        from mcpaccess import inference
        r = inference.study(DB, data.original_rates(RAW))
        (RESULTS / "inference.json").write_text(json.dumps(r, indent=1) + "\n", encoding="utf-8")
        print(json.dumps(r["rules"], indent=1))
    elif args.command == "assistant":
        from mcpaccess import assistant_run
        assistant_run.run(DB, args.model_path, RESULTS / "assistant.jsonl", memory=ROOT / "data" / "llm_memory.jsonl")
    elif args.command == "report":
        from mcpaccess import demo, plotting, report
        metrics = report.build(DB, RESULTS)
        plotting.draw(metrics, ROOT / "assets" / "mcp_data_access.png")
        demo.build(DB, RESULTS, ROOT / "docs" / "data.js")


if __name__ == "__main__":
    main()
