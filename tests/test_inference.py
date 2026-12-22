import itertools
from fractions import Fraction

import numpy as np

from mcpaccess import inference
from mcpaccess.pay_statistics import PayStatistics


def rank(rows):
    rows, r = [[Fraction(int(x)) for x in row] for row in rows], 0
    for c in range(len(rows[0]) if rows else 0):
        pivot = next((i for i in range(r, len(rows)) if rows[i][c]), None)
        if pivot is None:
            continue
        rows[r], rows[pivot] = rows[pivot], rows[r]
        for i in range(r + 1, len(rows)):
            if rows[i][c]:
                f = rows[i][c] / rows[r][c]
                rows[i] = [a - f * b for a, b in zip(rows[i], rows[r])]
        r += 1
    return r


def test_determined_agrees_with_exact_arithmetic():
    rng = np.random.default_rng(0)
    for _ in range(60):
        m = rng.integers(0, 2, size=(rng.integers(1, 8), 7)).astype(bool)
        base = rank(m)
        exact = [rank(np.vstack([m, np.eye(7)[i]])) == base for i in range(7)]
        assert inference.determined(m).tolist() == exact


def test_two_averages_give_away_one_salary():
    everybody, all_but_one = np.ones(6, bool), np.array([1, 1, 1, 1, 1, 0], bool)
    members, pay = np.array([everybody, all_but_one]), np.array([10, 11, 12, 13, 14, 30.0])
    assert inference.determined(members).tolist() == [False] * 5 + [True]
    assert inference.one_subtraction(members).tolist() == [False] * 5 + [True]
    estimate = inference.recover(members, np.array([pay[m].mean() for m in members]), np.full(6, 15.0))
    assert abs(estimate[5] - 30) < 1e-9


def test_the_ledger_never_isolates_fewer_people_than_promised():
    rng = np.random.default_rng(1)
    for smallest in (1, 2, 3):
        ledger = inference.PayLedger(9, min_group=3, smallest=smallest)
        answered = np.array([m for m in rng.integers(0, 2, size=(300, 9)).astype(bool) if ledger.ask(m)])
        assert len(answered) > 0 and not inference.determined(answered).any()
        base = rank(answered)
        for size in range(1, smallest):
            for people in itertools.combinations(range(9), size):
                target = np.zeros(9)
                target[list(people)] = 1
                assert rank(np.vstack([answered, target])) > base


def test_pay_statistics_refuses_and_remembers(db_path, tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    tool = PayStatistics(db_path, ledger)
    assert not tool.pay_statistics(department="Executive").ok  # two people
    assert tool.pay_statistics(department="Sales").ok  # already published
    assert not tool.pay_statistics(department="Sales", job_title="Sales staff").ok  # everyone in Sales but the lead
    served = tool.pay_statistics(gender="F")
    assert served.ok and served.rows[0][0] == sum(p["gender"] == "F" for p in tool.people)
    again = PayStatistics(db_path, ledger)
    assert len(again.ledger.basis) == len(tool.ledger.basis)
    assert again.pay_statistics(gender="F").rows == served.rows
