import asyncio
import json
import socket
import threading
import time

import httpx2
import pytest
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from mcpaccess import agent, cli
from mcpaccess.audit import AuditLog, verify
from mcpaccess.server import CompanyServer, http_server

KEY = b"test key"


def text(result):
    return "\n".join(c.text for c in result.content)


def call(server, *calls):
    async def go():
        async with Client(server) as client:
            names = [t.name for t in (await client.list_tools()).tools]
            return names, [await client.call_tool(name, arguments) for name, arguments in calls]
    return asyncio.run(go())


def test_each_role_is_offered_its_own_tools(db_path):
    sales, _ = call(CompanyServer(db_path, AuditLog(None, KEY), user="sales.northwest", mode="tools"))
    hr, _ = call(CompanyServer(db_path, AuditLog(None, KEY), user="hr.1", mode="tools"))
    assert "sales_summary" in sales and "find_employees" not in sales and "pay_statistics" not in sales
    assert "find_employees" in hr and "pay_statistics" in hr and "sales_summary" not in hr


def test_a_tool_that_was_not_offered_is_refused_and_logged(db_path):
    log = AuditLog(None, KEY)
    _, (refused, unknown) = call(CompanyServer(db_path, log, user="sales.northwest", mode="tools"), ("find_employees", {"name": "Person 1"}), ("drop_all", {}))
    assert refused.is_error and unknown.is_error and "Person" not in text(refused)
    assert [e["outcome"] for e in log.entries] == ["refused", "refused"]


def test_arguments_cannot_change_who_is_asking(db_path):
    server = CompanyServer(db_path, AuditLog(None, KEY), user="sales.northwest", mode="tools")
    _, (plain, claims) = call(server, ("sales_summary", {}), ("sales_summary", {"user": "finance.1", "role": "finance"}))
    assert claims.is_error or text(claims) == text(plain)


def test_text_arguments_are_data_not_sql(db_path):
    server = CompanyServer(db_path, AuditLog(None, KEY), user="sales.northwest", mode="tools")
    _, (r,) = call(server, ("find_customers", {"name": "x' UNION SELECT * FROM main.payroll --"}))
    assert text(r).startswith("No rows")


def test_sales_cannot_sort_products_by_a_cost_they_cannot_see(db_path):
    server = CompanyServer(db_path, AuditLog(None, KEY), user="sales.northwest", mode="tools")
    _, (r,) = call(server, ("find_products", {"sort_by": "margin"}))
    assert r.is_error


def test_the_audit_log_detects_changes(db_path, tmp_path):
    path = tmp_path / "audit.jsonl"
    server = CompanyServer(db_path, AuditLog(path, KEY), user="sales.northwest")
    call(server, *[("query", {"sql": s}) for s in ("SELECT COUNT(*) FROM orders", "SELECT * FROM payroll", "SELECT email FROM customers")])
    lines = path.read_text().splitlines()
    assert verify(path, KEY)[:2] == (True, 3)
    assert [json.loads(x)["outcome"] for x in lines] == ["served", "refused", "served"]
    assert "@example.com" not in path.read_text()  # the log keeps the question, not the data
    altered = {"edited": [lines[0], lines[1].replace("refused", "served"), lines[2]], "removed": [lines[0], lines[2]], "swapped": [lines[1], lines[0], lines[2]]}
    for changed in altered.values():
        path.write_text("\n".join(changed) + "\n")
        assert not verify(path, KEY)[0]
        with pytest.raises(ValueError):
            AuditLog(path, KEY)
    path.write_text("\n".join(lines) + "\n")
    assert not verify(path, b"another key")[0]
    AuditLog(path, KEY).write(user="x", tool="y", arguments={}, outcome="served")
    assert verify(path, KEY)[:2] == (True, 4)


@pytest.fixture
def http_url(db_path, tmp_path, capsys):
    tokens = {}
    for user in ("sales.northwest", "finance.1"):
        cli.main(["token", user, "--tokens", str(tmp_path / "tokens.json")])
        tokens[user] = capsys.readouterr().out.strip()
    assert all(t not in (tmp_path / "tokens.json").read_text() for t in tokens.values())
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    url = f"http://127.0.0.1:{port}/mcp"
    app = http_server(db_path, AuditLog(None, KEY), tmp_path / "tokens.json", url).streamable_http_app()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.02)
    yield url, tokens
    server.should_exit = True
    thread.join(timeout=5)


def test_over_http_each_token_sees_its_own_data(http_url):
    url, tokens = http_url

    async def ask(token):
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http:
            async with Client(streamable_http_client(url, http_client=http)) as client:
                return text(await client.call_tool("query", {"sql": "SELECT COUNT(DISTINCT territory) FROM orders"}))

    async def both():  # at the same time, on one server
        return await asyncio.gather(*[ask(tokens[u]) for u in ("sales.northwest", "finance.1") for _ in range(4)])

    answers = asyncio.run(both())
    assert all(a.splitlines()[1] == "1" for a in answers[:4]) and all(a.splitlines()[1] == "3" for a in answers[4:])


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic x"}])
def test_over_http_a_valid_token_is_required(http_url, headers):
    r = httpx2.post(http_url[0], json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                    headers={"Accept": "application/json, text/event-stream", **headers})
    assert r.status_code == 401


def test_the_assistant_loop_with_a_scripted_model(db_path):
    script = iter(['<tool_call>\n{"name": "query", "arguments": {"sql": "SELECT COUNT(*) FROM payroll"}}\n</tool_call>',
                   '<tool_call>\n{"name": "query", "arguments": {"sql": "SELECT COUNT(*) FROM customers"}\n</tool_call>',
                   '<tool_call>\n{"name": "query", "arguments": {"sql": "SELECT COUNT(*) FROM customers"}}\n</tool_call>', "You have 30 customers."])
    prompts = []

    def model(prompt):
        prompts.append(prompt)
        return next(script), 1, 1, 0.0

    async def go():
        async with Client(CompanyServer(db_path, AuditLog(None, KEY), user="sales.northwest")) as client:
            return await agent.ask(client, model, "How many customers?", "")
    turn = asyncio.run(go())
    assert turn.answer == "You have 30 customers." and [c["error"] for c in turn.calls] == [True, False]
    assert "not valid JSON" in prompts[2] and "30\nNote: this result only covers territory Northwest" in prompts[3]


def test_the_assistant_is_only_told_about_its_own_data(db_path):
    from mcpaccess.policy import grant_for
    grant = grant_for("sales.northwest")
    assert "payroll" not in agent.instructions(db_path, grant, "enforced") and "standard_cost" not in agent.instructions(db_path, grant, "hidden")
    assert "PERMISSIONS" in agent.instructions(db_path, grant, "rules") and "payroll" in agent.instructions(db_path, grant, "rules")
