"""A small made-up company with the real schema, so that the tests need no download."""

import random
import sqlite3

import pytest

from mcpaccess import policy
from mcpaccess.data import SCHEMA


@pytest.fixture(scope="session")
def db_path(tmp_path_factory):
    path = tmp_path_factory.mktemp("db") / "company.db"
    rng = random.Random(3)
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    departments = {"Sales": 9, "Production": 24, "Finance": 8, "Purchasing": 7, "Executive": 2}
    n = 0
    for department, size in departments.items():
        for k in range(size):
            n += 1
            db.execute("INSERT INTO employees VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (n, f"Person {n}", f"{department} {'lead' if k == 0 else 'staff'}", department, rng.choice("FM"), rng.choice("SM"),
                        f"19{rng.randint(60, 99)}-01-01", f"{rng.randint(2008, 2011)}-02-03", rng.randint(0, 90), rng.randint(20, 80), f"ID{n:05}"))
            db.execute("INSERT INTO payroll VALUES(?,?,?)", (n, round(rng.uniform(9, 60), 2), "2011-01-01"))
    db.execute("INSERT INTO payroll_by_department SELECT department, COUNT(*), ROUND(AVG(hourly_rate), 2) FROM employees "
               "JOIN payroll USING(employee_id) GROUP BY 1 HAVING COUNT(*) >= 5")
    territories = ["Northwest", "Canada", "Germany"]
    for i in range(1, 5):
        db.execute("INSERT INTO sales_people VALUES(?,?,?,?,?,?)", (i, f"Person {i}", territories[i % 3], 250000.0, 1000.0 * i, 0.01))
    for i in range(1, 91):
        db.execute("INSERT INTO customers VALUES(?,?,?,?,?,?)", (i, f"Shop {i}", rng.choice(["store", "person"]), territories[i % 3], f"c{i}@example.com", f"555-01{i:02}"))
    for i in range(1, 25):
        cost = round(rng.uniform(5, 900), 2)
        db.execute("INSERT INTO products VALUES(?,?,?,?,?,?)", (i, f"Bike {i}", rng.choice(["Bikes", "Clothing"]), "Any", round(cost * 1.6, 2), cost))
    for i in range(1, 401):
        c = rng.randint(1, 90)
        total = round(rng.uniform(20, 9000), 2)
        db.execute("INSERT INTO orders VALUES(?,?,?,?,?,?,?,?)", (i, f"202{rng.randint(3, 5)}-03-{rng.randint(10, 28)}", c, rng.choice([None, 1, 2, 3, 4]),
                                                                  territories[c % 3], rng.choice(["online", "sales team"]), total, round(total * 1.1, 2)))
        db.execute("INSERT INTO order_lines VALUES(?,?,?,?,?)", (i, rng.randint(1, 24), 1, total, total))
    for i in range(1, 13):
        db.execute("INSERT INTO vendors VALUES(?,?,?,?,?)", (i, f"Vendor {i}", rng.randint(1, 5), i % 2, 1))
        db.execute("INSERT INTO purchase_orders VALUES(?,?,?,?,?)", (i, "2024-05-05", i, "complete", 100.0 * i))
        db.execute("INSERT INTO customer_notes VALUES(?,?,?,?,?,?)", (i, i, f"Shop {i}", territories[i % 3], "2025-01-01", f"Note {i}"))
        db.execute("INSERT INTO vendor_notes VALUES(?,?,?,?,?)", (i, i, f"Vendor {i}", "2025-01-01", f"Note {i}"))
        db.execute("INSERT INTO applicants VALUES(?,?,?,?,?)", (i, f"Applicant {i}", "Buyer", "2025-01-01", f"CV {i}"))
    db.commit()
    db.close()
    return path


@pytest.fixture(params=sorted(policy.load()["users"]))
def grant(request):
    return policy.grant_for(request.param)
