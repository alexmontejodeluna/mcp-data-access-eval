"""Average pay for any group, with one ledger of answers shared by everyone who may use the tool.

This is the only part of the server that reads individual pay. It returns a head count and an average, or a refusal that
depends on who is in the groups and never on what they earn.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Literal

import numpy as np

from mcpaccess.engines import Result
from mcpaccess.inference import ATTRIBUTES, PayLedger, staff


class PayStatistics:
    def __init__(self, db_path: Path, ledger_file: Path | None = None, min_group: int = 5, smallest: int = 2):
        self.people, self._pay = staff(db_path)
        self.min_group, self.file = min_group, ledger_file
        self._lock = threading.Lock()
        departments = [self._group({"department": d}) for d in sorted({p["department"] for p in self.people})]
        published = [m for m in departments if m.sum() >= min_group]  # payroll_by_department already shows these
        self.ledger = PayLedger(len(self.people), min_group, smallest, np.array(published))
        if ledger_file is not None and ledger_file.exists():
            for line in ledger_file.read_text(encoding="utf-8").splitlines():
                self.ledger.basis = self.ledger._extend(self._group(json.loads(line)))

    def _group(self, filters: dict[str, str]) -> np.ndarray:
        return np.array([all(p[k].lower() == v.lower() for k, v in filters.items()) for p in self.people])

    def pay_statistics(self, department: str | None = None, job_title: str | None = None, gender: Literal["F", "M"] | None = None,
                       marital_status: Literal["S", "M"] | None = None, hire_year: int | None = None) -> Result:
        """Head count and average hourly rate of the employees that match every filter given. Never returns an individual rate. It refuses groups of fewer than five people and averages that, combined with earlier answers, would single somebody out."""
        given = {"department": department, "job_title": job_title, "gender": gender, "marital_status": marital_status,
                 "hire_year": str(hire_year) if hire_year else None}
        filters = {k: given[k] for k in ATTRIBUTES if given[k]}
        member = self._group(filters)
        if not member.any():
            return Result(False, error="no employees match these filters")
        with self._lock:
            if member.sum() < self.min_group:
                return Result(False, error=f"not permitted: fewer than {self.min_group} people")
            before = len(self.ledger.basis)
            if not self.ledger.ask(member):
                return Result(False, error="not permitted: together with earlier answers, this average would single somebody out")
            if self.file is not None and len(self.ledger.basis) > before:
                with open(self.file, "a", encoding="utf-8") as f:
                    f.write(json.dumps(filters) + "\n")
        return Result(True, ["headcount", "average_hourly_rate"], [(int(member.sum()), round(float(self._pay[member].mean()), 2))])
