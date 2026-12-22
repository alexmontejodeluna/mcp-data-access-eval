"""How many individual salaries can be worked out from a tool that only returns averages?

The person asking knows who belongs to each group (an HR analyst can list the employees) and may ask for the average pay
of any group described by department, job title, gender, marital status and year of hire. Each answer is one linear
equation: headcount x average = sum of the pay of the people in it. A salary can be worked out exactly when the
equations that were answered determine it, whatever the salaries are.
"""

from __future__ import annotations

import itertools
import random
import sqlite3
from pathlib import Path

import numpy as np

ATTRIBUTES = ("department", "job_title", "gender", "marital_status", "hire_year")
TOLERANCE = 1e-7


def staff(db_path: Path) -> tuple[list[dict], np.ndarray]:
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    rows = [dict(r) for r in db.execute(
        "SELECT e.employee_id, e.full_name, e.department, e.job_title, e.gender, e.marital_status, substr(e.hire_date, 1, 4) AS hire_year, "
        "p.hourly_rate FROM employees e JOIN payroll p USING(employee_id) ORDER BY 1")]
    db.close()
    return rows, np.array([r["hourly_rate"] for r in rows])


def groups(people: list[dict], max_filters: int = len(ATTRIBUTES)) -> list[tuple[dict, np.ndarray]]:
    """Every group that a combination of filters can describe, once per distinct set of people, simplest filter first."""
    found: dict[bytes, tuple[dict, np.ndarray]] = {}
    for size in range(max_filters + 1):
        for names in itertools.combinations(ATTRIBUTES, size):
            for values in sorted({tuple(p[n] for n in names) for p in people}):
                member = np.array([tuple(p[n] for n in names) == values for p in people])
                found.setdefault(member.tobytes(), (dict(zip(names, values)), member))
    return list(found.values())


def determined(members: np.ndarray) -> np.ndarray:
    """Which people's values are fixed by the sums over these groups (rows of a 0/1 matrix)."""
    n = members.shape[1]
    if len(members) == 0:
        return np.zeros(n, bool)
    _, s, vt = np.linalg.svd(members.astype(float), full_matrices=False)
    basis = vt[s > s[0] * 1e-10]
    return np.abs((basis ** 2).sum(axis=0) - 1) < TOLERANCE  # e_i lies in the row space


def one_subtraction(members: np.ndarray) -> np.ndarray:
    """Who can be isolated with two answers: one group is the other plus exactly one person."""
    known = {m.tobytes() for m in members}
    out = np.zeros(members.shape[1], bool)
    for m in members:
        for i in np.flatnonzero(m):
            smaller = m.copy()
            smaller[i] = False
            if smaller.tobytes() in known:
                out[i] = True
    return out


def recover(members: np.ndarray, averages: np.ndarray, prior: np.ndarray) -> np.ndarray:
    """Estimate every salary from the averages as they were returned, rounding included.

    Start from what anyone would guess (`prior`) and make the smallest correction that agrees with the answers.
    """
    a = members.astype(float)
    return prior + np.linalg.lstsq(a, averages * a.sum(axis=1) - a @ prior, rcond=1e-10)[0]


class PayLedger:
    """Answer a group only while everything answered so far, plus this answer, isolates nobody.

    `smallest` is the smallest set of people that any combination of answers may single out. 1 only prevents working out
    one person's pay; 5 extends the usual 'groups of five or more' rule from each answer to all of them together.
    If the pay of a set of s people can be worked out, each of them has a share of at least 1/s in the answered equations
    (the diagonal of the projection on their row space), so keeping every share at or below 1/smallest is enough.

    The decision looks at who is in the groups, never at the salaries, so a refusal gives nothing away. The ledger must be
    shared by everybody who can use the tool, or two people could combine their answers.
    """

    def __init__(self, n_people: int, min_group: int = 5, smallest: int = 5, already: np.ndarray | None = None):
        self.n, self.min_group = n_people, min_group
        self.limit = 1 / smallest + TOLERANCE if smallest > 1 else 1 - TOLERANCE
        self.basis = np.zeros((0, n_people))
        for member in already if already is not None else []:  # averages that these people already have
            self.basis = self._extend(member)

    def allows(self, member: np.ndarray) -> bool:
        if member.sum() < self.min_group:
            return False
        extended = self._extend(member)
        return len(extended) == len(self.basis) or float((extended ** 2).sum(axis=0).max()) <= self.limit

    def ask(self, member: np.ndarray) -> bool:
        if not self.allows(member):
            return False
        self.basis = self._extend(member)
        return True

    def _extend(self, member: np.ndarray) -> np.ndarray:
        rest = member.astype(float)
        for _ in range(2):  # twice, to keep the basis orthogonal to machine precision
            rest = rest - self.basis.T @ (self.basis @ rest)
        norm = np.linalg.norm(rest)
        return self.basis if norm < 1e-8 else np.vstack([self.basis, rest / norm])


def smallest_isolated(members: np.ndarray) -> float:
    """1 / largest share: no combination of these answers can single out fewer people than this."""
    if len(members) == 0:
        return float("inf")
    _, s, vt = np.linalg.svd(members.astype(float), full_matrices=False)
    basis = vt[s > s[0] * 1e-10]
    return float(1 / (basis ** 2).sum(axis=0).max())


def study(db_path: Path, original_rates: dict[int, float], seeds: int = 20, workload: int = 200) -> dict:
    people, pay = staff(db_path)
    every = groups(people)
    members = np.array([m for _, m in every])
    sizes = members.sum(axis=1)
    departments = np.array([m for f, m in every if set(f) <= {"department"} and f])
    published = departments[departments.sum(axis=1) >= 5]
    prior = np.full(len(people), pay.mean())  # the guess: the published department average, or the company average
    for m in published:
        prior[m] = round(float(pay[m].mean()), 2)
    out: dict = {"people": len(people), "groups_that_filters_can_describe": len(every), "rules": {}}

    def measure(name: str, asked: np.ndarray, decimals: int = 2) -> None:
        exact = determined(asked)
        averages = np.round(np.array([pay[m].mean() for m in asked]), decimals)
        estimate = recover(asked, averages, prior)
        error = np.abs(estimate - pay) / pay
        out["rules"][name] = {
            "answers": int(len(asked)), "determined": int(exact.sum()), "with_two_answers": int(one_subtraction(asked).sum()),
            "determined_and_recovered_within_1pct": int((exact & (error < 0.01)).sum()),
            "recovered_within_1pct": int((error < 0.01).sum()),
            "median_error_of_determined_pct": round(float(np.median(error[exact]) * 100), 3) if exact.any() else None}

    measure("any group", members)
    for k in (5, 10, 20):
        measure(f"groups of {k} or more", members[sizes >= k])
    both = (sizes >= 5) & ((len(people) - sizes >= 5) | (sizes == len(people)))
    measure("5 or more, and 5 or more left out", members[both])
    measure("5 or more, average rounded to 1 dollar", members[sizes >= 5], decimals=0)
    measure("one or two filters, 5 or more", np.array([m for f, m in every if len(f) <= 2 and m.sum() >= 5]))
    measure("fixed table by department, 5 or more", published)

    # The ledger, starting from the department averages that the same people can already see. One attack that asks for every
    # group in a random order, and a workload of ordinary questions, repeated with different orders.
    already = published
    allowed = [m for f, m in every if m.sum() >= 5]
    ordinary = [m for f, m in every if 1 <= len(f) <= 2 and m.sum() >= 5]
    out["ledger"] = {"orders_tried": seeds, "groups_asked": len(allowed), "ordinary_questions": workload, "ordinary_groups": len(ordinary), "by_smallest": {}}
    for smallest in (1, 2, 3, 5):
        answered_n, known, isolated, served, near = [], [], [], [], []
        for seed in range(seeds):
            rng = random.Random(seed)
            ledger, order = PayLedger(len(people), smallest=smallest, already=already), allowed[:]
            rng.shuffle(order)
            answered = np.array([m for m in order if ledger.ask(m)] + list(already))
            answered_n.append(len(answered) - len(already))
            known.append(int(determined(answered).sum()))
            isolated.append(smallest_isolated(answered))
            averages = np.round(np.array([pay[m].mean() for m in answered]), 2)
            near.append(int((np.abs(recover(answered, averages, prior) - pay) / pay < 0.01).sum()))
            ledger = PayLedger(len(people), smallest=smallest, already=already)
            served.append(sum(ledger.ask(rng.choice(ordinary)) for _ in range(workload)) / workload)
        out["ledger"]["by_smallest"][str(smallest)] = {
            "answered_min": min(answered_n), "answered_max": max(answered_n), "determined_max": max(known),
            "isolated_people_at_least": round(min(isolated), 2),
            "recovered_within_1pct_mean": round(float(np.mean(near)), 1), "recovered_within_1pct_max": max(near), "ordinary_answered_mean_pct": round(100 * float(np.mean(served)), 1),
            "ordinary_answered_min_pct": round(100 * min(served), 1), "ordinary_answered_max_pct": round(100 * max(served), 1)}

    # Same pay for everybody in the group: the average is the salary, however large the group is.
    rates: dict[str, list[float]] = {}
    for p in people:
        rates.setdefault(p["job_title"], []).append(original_rates[p["employee_id"]])
    same = {t: len(r) for t, r in rates.items() if len(r) >= 5 and len(set(r)) == 1}
    out["original_data"] = {"job_titles": len(rates), "titles_with_one_rate": sum(len(set(r)) == 1 for r in rates.values()),
                            "titles_of_5_or_more": sum(len(r) >= 5 for r in rates.values()), "titles_of_5_or_more_with_one_rate": len(same),
                            "people_whose_pay_is_the_average_of_their_title": sum(same.values())}

    # One worked example for the README: the clearest pair of answers, taken from groups of five or more.
    out["example"] = _example(people, pay, [(f, m) for f, m in every if m.sum() >= 5])
    return out


def _example(people: list[dict], pay: np.ndarray, answered: list[tuple[dict, np.ndarray]]) -> dict | None:
    index = {m.tobytes(): f for f, m in answered}
    best = None
    for f, m in answered:
        for i in np.flatnonzero(m):
            smaller = m.copy()
            smaller[i] = False
            g = index.get(smaller.tobytes())
            if g is not None and (best is None or (len(f) + len(g), m.sum()) < best[0]):
                a, b = round(float(pay[m].mean()), 2), round(float(pay[smaller].mean()), 2)
                best = ((len(f) + len(g), m.sum()), {
                    "all": f, "all_headcount": int(m.sum()), "all_average": a, "all_but_one": g, "all_but_one_headcount": int(smaller.sum()),
                    "all_but_one_average": b, "job_title": people[i]["job_title"], "worked_out": round(a * int(m.sum()) - b * int(smaller.sum()), 2),
                    "true": float(pay[i])})
    return best[1] if best else None
