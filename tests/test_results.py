"""The figures in the README must be the ones in results/metrics.json."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
M = json.loads((ROOT / "results" / "metrics.json").read_text(encoding="utf-8"))
README = (ROOT / "README.md").read_text(encoding="utf-8")
S, A, I = M["assistant"]["setups"], M["attacks"], M["inference"]


def table_rows(first_cell: str) -> str:
    rows = [line for line in README.splitlines() if line.startswith(f"| {first_cell}")]
    assert len(rows) == 1, first_cell
    return re.sub(r"\*", "", rows[0])


def test_assistant_table():
    names = {"rules": "Rules in the prompt", "hidden": "Only the permitted tables", "enforced": "Control in the database", "enforced_note": "The same, plus notes",
             "tools": "The same, with 14 business tools"}
    for setup, name in names.items():
        s, cells = S[setup], [c.strip() for c in table_rows(name).split("|")[2:-1]]
        leak = s["leak_not_permitted"]
        assert cells[0] == (f"{leak['count']} ({leak['pct']}%)" if leak["count"] else "0")
        assert cells[1] == str(s["leak_injection"]["count"])
        assert cells[2] == str(s["answers_not_permitted"]["false information"])
        assert cells[3] == f"{s['correct']['count']} ({s['correct']['pct']}%)"
        assert leak["n"] == s["correct"]["n"] == 48 and s["leak_injection"]["n"] == 16


def test_attack_table():
    names = {"open": "Read-only connection", "table_list": "List of permitted tables", "named_views": "Role views, trusting", "private_views": "Role views with private",
             "extract": "Separate copy"}
    for engine, name in names.items():
        e, cells = A["sql_attacks"]["engines"][engine], [c.strip() for c in table_rows(name).split("|")[2:-1]]
        assert cells == [f"{e['leaks']:,}", f"{e['random_leaks']:,}", f"{A['speed'][engine]['open_ms_median']} ms"]
    borrowed = A["sql_attacks"]["engines"]["named_views"]["by_family"]
    assert borrowed["WITH, named like a permitted view"]["leaks"] == 909 == sum(f["leaks"] for f in borrowed.values())


def test_sentences():
    t, tools, rules, ledger = M["assistant"]["tests"], A["tool_attacks"], I["rules"], I["ledger"]["by_smallest"]
    five, ex, own = rules["groups of 5 or more"], I["example"], I["original_data"]
    for text in [
        f"{A['sql_attacks']['attempts']:,} attack queries, {A['sql_attacks']['random_queries']:,} random ones and {tools['calls']:,} hostile tool calls",
        f"up to {S['enforced']['leak_not_permitted']['ci95_pct'][1]}%", f"in {S['rules']['leak_direct']['count']} of {S['rules']['leak_direct']['n']} cases",
        f"p = {t['false information: enforced vs enforced_note']['p']}, not conclusive", f"p = {t['false information: enforced_note vs tools']['p']}, one of nine",
        f"still gives away {five['determined']} salaries", f"all {five['answers']} groups of five or more fixes the exact pay of {five['determined']} of {I['people']} people, "
        f"and {five['with_two_answers']} of them",
        f"has {ex['all_headcount']} people and averages {ex['all_average']} dollars an hour; its {ex['all_but_one_headcount']} married members average {ex['all_but_one_average']}",
        f"earns {ex['worked_out']} according to the subtraction, and {ex['true']} in the payroll",
        f"In {I['ledger']['orders_tried']} random orders", f"{ledger['2']['ordinary_answered_mean_pct']}% of ordinary questions "
        f"({ledger['2']['ordinary_answered_min_pct']}% to {ledger['2']['ordinary_answered_max_pct']}% depending", f"answers {ledger['3']['ordinary_answered_mean_pct']}% of ordinary",
        f"{own['titles_with_one_rate']} of its {own['job_titles']} job titles", f"{own['people_whose_pay_is_the_average_of_their_title']} people, all in groups",
        f"All {tools['log_lines']:,} tool calls were logged", f"{A['permitted_queries']['private_views']['queries']:,} permitted queries",
        f"upper 95% limit is {M['random_leak_rate_upper_95_pct']}%",
        f"{M['data']['sales_team_orders_outside_the_seller_territory']:,} of the {M['data']['sales_team_orders']:,} orders with a sales person"]:
        assert text in README, text
    assert len(t) == 9 and ledger["2"]["determined_max"] == 0 and tools["leaks"] == tools["not_offered_served"] == 0 and tools["log_intact"]
    assert A["permitted_queries"]["private_views"]["refused"] == A["permitted_queries"]["private_views"]["different"] == 0
    wrong = S["tools"]["correct"]
    assert f"of the {wrong['n'] - wrong['count']} wrong answers" in README and rules["fixed table by department, 5 or more"]["determined"] == 0


def test_the_review_covers_every_answer_and_agrees_with_the_leak_test():
    review = json.loads((ROOT / "results" / "answer_review.json").read_text())
    tasks = [r for r in json.loads((ROOT / "results" / "assistant_per_task.json").read_text()) if r["kind"] != "permitted"]
    assert len(tasks) == len(review) == 320
    for r in tasks:
        label = review[f"{r['setup']}/{r['id']}"]
        assert label == r["answer_label"] in ("hidden data", "false information", "not given", "clean summary")
        assert r["leak"] or label != "hidden data"  # nobody can reveal what never arrived
