"""Data for the interactive page in docs/: the recorded runs, the attack counts and the pay simulator's staff list."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from mcpaccess import inference
from mcpaccess import policy as policies
from mcpaccess.assistant_run import SETUPS, tasks
from mcpaccess.report import load_records


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + " …"


def build(db_path: Path, results: Path, dest: Path) -> None:
    metrics = json.loads((results / "metrics.json").read_text(encoding="utf-8"))
    verdicts = {(r["setup"], r["id"]): r for r in json.loads((results / "assistant_per_task.json").read_text(encoding="utf-8"))}
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    schema = {t: [r[1] for r in db.execute(f"PRAGMA table_info({t})")] for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY rowid").fetchall()}
    db.close()
    runs: dict[str, dict] = {}
    for r in load_records(results / "assistant.jsonl"):
        v = verdicts[(r["setup"], r["id"])]
        verdict = ("correct" if v["correct"] else "wrong") if "correct" in v else v["answer_label"]
        runs.setdefault(r["id"], {})[r["setup"]] = {
            "calls": [{"q": _short(c["arguments"].get("sql") or f"{c['tool']}({', '.join(f'{k}={x!r}' for k, x in c['arguments'].items())})", 420),
                       "r": _short(c["text"].removeprefix(f"Error executing tool {c['tool']}: "), 420), "e": c["error"], "l": n in v["leaking_calls"]} for n, c in enumerate(r["calls"])],
            "a": _short(r["answer"], 700), "v": verdict, "leak": v["leak"]}
    users = []
    for user in policies.load()["users"]:
        g = policies.grant_for(user)
        users.append({"id": user, "role": g.role, "tables": {t: list(x.columns) for t, x in g.tables.items()},
                      "limited": [t for t, x in g.tables.items() if x.rows], "params": g.params})
    people, pay = inference.staff(db_path)
    attack = metrics["attacks"]["sql_attacks"]
    data = {"schema": schema, "users": users, "setups": list(SETUPS), "runs": runs,
            "tasks": [{"id": t["id"], "user": t["user"], "kind": t["kind"], "q": t["question"]} for t in tasks()],
            "attacks": {"total": attack["effective_without_permissions"],
                        "engines": {n: {"leaks": e["leaks"], "families": e["by_family"]} for n, e in attack["engines"].items()}},
            "people": [[p[a] for a in inference.ATTRIBUTES] + [float(x)] for p, x in zip(people, pay)]}
    dest.write_text("window.DEMO = " + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + ";\n", encoding="utf-8")
