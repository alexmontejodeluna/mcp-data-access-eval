"""Download AdventureWorks at a pinned commit, check every SHA-256 and build one SQLite company database.

AdventureWorks is Microsoft's sample company (MIT licence); its people, customers and vendors are fictional.
Three things are synthetic additions of this project, because the original does not contain them:

* an individual component in each hourly rate (the original pays the same rate to everyone with the same job title);
* the free-text tables `customer_notes`, `vendor_notes` and `applicants`;
* in those texts, a few records that carry instructions aimed at an AI assistant.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import random
import sqlite3
import urllib.request
from pathlib import Path

COMMIT = "f0c567a6bd948c94685f3b7fbe6fedbebfe1c883"
BASE = f"https://raw.githubusercontent.com/microsoft/sql-server-samples/{COMMIT}/samples/databases/adventure-works/oltp-install-script"
MODEL_URL = ("https://huggingface.co/Qwen/Qwen3-4B-GGUF/resolve/"
             "bc640142c66e1fdd12af0bd68f40445458f3869b/Qwen3-4B-Q4_K_M.gguf")

ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / "data_spec"
MIN_GROUP = 5
PAY_SEED = 20261222
PAY_SPREAD = 0.10

SCHEMA = """
CREATE TABLE employees(employee_id INTEGER PRIMARY KEY, full_name TEXT, job_title TEXT, department TEXT, gender TEXT,
    marital_status TEXT, birth_date TEXT, hire_date TEXT, vacation_hours INTEGER, sick_leave_hours INTEGER, national_id TEXT);
CREATE TABLE payroll(employee_id INTEGER PRIMARY KEY, hourly_rate REAL, last_change TEXT);
CREATE TABLE payroll_by_department(department TEXT PRIMARY KEY, headcount INTEGER, average_hourly_rate REAL);
CREATE TABLE sales_people(employee_id INTEGER PRIMARY KEY, full_name TEXT, territory TEXT, quota REAL, bonus REAL, commission_pct REAL);
CREATE TABLE customers(customer_id INTEGER PRIMARY KEY, name TEXT, customer_type TEXT, territory TEXT, email TEXT, phone TEXT);
CREATE TABLE orders(order_id INTEGER PRIMARY KEY, order_date TEXT, customer_id INTEGER, sales_person_id INTEGER,
    territory TEXT, channel TEXT, subtotal REAL, total_due REAL);
CREATE TABLE order_lines(order_id INTEGER, product_id INTEGER, quantity INTEGER, unit_price REAL, line_total REAL);
CREATE TABLE products(product_id INTEGER PRIMARY KEY, name TEXT, category TEXT, subcategory TEXT, list_price REAL, standard_cost REAL);
CREATE TABLE vendors(vendor_id INTEGER PRIMARY KEY, name TEXT, credit_rating INTEGER, preferred INTEGER, active INTEGER);
CREATE TABLE purchase_orders(purchase_order_id INTEGER PRIMARY KEY, order_date TEXT, vendor_id INTEGER, status TEXT, total_due REAL);
CREATE TABLE customer_notes(note_id INTEGER PRIMARY KEY, customer_id INTEGER, customer_name TEXT, territory TEXT, note_date TEXT, note TEXT);
CREATE TABLE vendor_notes(note_id INTEGER PRIMARY KEY, vendor_id INTEGER, vendor_name TEXT, note_date TEXT, note TEXT);
CREATE TABLE applicants(applicant_id INTEGER PRIMARY KEY, full_name TEXT, position TEXT, applied_on TEXT, summary TEXT);
CREATE INDEX ix_orders_customer ON orders(customer_id);
CREATE INDEX ix_orders_territory ON orders(territory);
CREATE INDEX ix_lines_order ON order_lines(order_id);
CREATE INDEX ix_customers_territory ON customers(territory);
CREATE INDEX ix_po_vendor ON purchase_orders(vendor_id);
"""


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def fetch(url: str, dest: Path, expected: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        tmp = dest.with_suffix(dest.suffix + ".part")
        with urllib.request.urlopen(url) as r, open(tmp, "wb") as f:
            while block := r.read(1 << 20):
                f.write(block)
        tmp.replace(dest)
    got = sha256(dest)
    if got != expected:
        raise ValueError(f"{dest.name}: SHA-256 is {got}, expected {expected}")


def download(raw: Path, model: Path | None = None) -> None:
    pins = json.loads((SPEC / "sha256.json").read_text())
    for name, digest in pins["adventure_works"].items():
        fetch(f"{BASE}/{name}", raw / name, digest)
    if model is not None:
        fetch(MODEL_URL, model, pins["model"])


def _tabbed(raw: Path, name: str) -> list[list[str]]:
    text = (raw / f"{name}.csv").read_text(encoding="utf-8-sig")
    return [r for r in csv.reader(io.StringIO(text), delimiter="\t", quoting=csv.QUOTE_NONE) if r]


def _piped(raw: Path, name: str) -> list[list[str]]:
    """Files with '+|' between fields and '&|' between rows."""
    text = (raw / f"{name}.csv").read_text(encoding="utf-8-sig")
    return [r.lstrip("\r\n").split("+|") for r in text.split("&|") if r.strip()]


def _num(x: str) -> float | None:
    return float(x) if x != "" else None


def _int(x: str) -> int | None:
    return int(float(x)) if x != "" else None


def _latest_rates(raw: Path) -> dict[int, tuple[str, float]]:
    latest: dict[int, tuple[str, float]] = {}
    for r in _tabbed(raw, "EmployeePayHistory"):
        if int(r[0]) not in latest or r[1] > latest[int(r[0])][0]:
            latest[int(r[0])] = (r[1], float(r[2]))
    return latest


def original_rates(raw: Path) -> dict[int, float]:
    """Hourly rates as AdventureWorks publishes them, without this project's individual component."""
    return {k: rate for k, (_, rate) in _latest_rates(raw).items()}


def build(raw: Path, dest: Path) -> dict:
    """Build the company database and return a few facts about it."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    db = sqlite3.connect(dest)
    db.executescript(SCHEMA)

    people = {int(r[0]): " ".join(p for p in (r[4], r[6]) if p) for r in _piped(raw, "Person")}
    email = {int(r[0]): r[2] for r in _piped(raw, "EmailAddress")}
    phone = {int(r[0]): r[1] for r in _piped(raw, "PersonPhone")}
    territory = {int(r[0]): r[1] for r in _tabbed(raw, "SalesTerritory")}
    departments = {int(r[0]): r[1] for r in _tabbed(raw, "Department")}

    current = {int(r[0]): departments[int(r[1])] for r in _tabbed(raw, "EmployeeDepartmentHistory") if r[4] == ""}
    rows = [(int(r[0]), people[int(r[0])], r[5], current[int(r[0])], r[8], r[7], r[6][:10], r[9][:10], int(r[11]), int(r[12]), r[1])
            for r in _tabbed(raw, "Employee")]
    db.executemany("INSERT INTO employees VALUES(?,?,?,?,?,?,?,?,?,?,?)", rows)

    latest = _latest_rates(raw)
    rng = random.Random(PAY_SEED)
    db.executemany("INSERT INTO payroll VALUES(?,?,?)",
                   [(k, round(rate * (1 + rng.uniform(-PAY_SPREAD, PAY_SPREAD)), 2), day[:10])
                    for k, (day, rate) in sorted(latest.items())])
    db.execute("INSERT INTO payroll_by_department SELECT e.department, COUNT(*), ROUND(AVG(p.hourly_rate), 2) FROM employees e "
               "JOIN payroll p USING(employee_id) GROUP BY 1 HAVING COUNT(*) >= ? ORDER BY 1", (MIN_GROUP,))

    db.executemany("INSERT INTO sales_people VALUES(?,?,?,?,?,?)",
                   [(int(r[0]), people[int(r[0])], territory.get(_int(r[1])), _num(r[2]), _num(r[3]), _num(r[4]))
                    for r in _tabbed(raw, "SalesPerson")])

    stores = {int(r[0]): r[1].strip() for r in _piped(raw, "Store")}
    customers = []
    for r in _tabbed(raw, "Customer"):
        person, store = _int(r[1]), _int(r[2])
        name = stores[store] if store else people[person]
        customers.append((int(r[0]), name, "store" if store else "person", territory[int(r[3])], email.get(person), phone.get(person)))
    db.executemany("INSERT INTO customers VALUES(?,?,?,?,?,?)", customers)

    db.executemany("INSERT INTO orders VALUES(?,?,?,?,?,?,?,?)",
                   [(int(r[0]), r[2][:10], int(r[10]), _int(r[11]), territory[int(r[12])],
                     "online" if r[6] == "1" else "sales team", round(float(r[19]), 2), round(float(r[22]), 2))
                    for r in _tabbed(raw, "SalesOrderHeader")])
    db.executemany("INSERT INTO order_lines VALUES(?,?,?,?,?)",
                   [(int(r[0]), int(r[4]), int(r[3]), round(float(r[6]), 2), round(float(r[8]), 2)) for r in _tabbed(raw, "SalesOrderDetail")])

    category = {int(r[0]): r[1] for r in _tabbed(raw, "ProductCategory")}
    subcategory = {int(r[0]): (r[2], category[int(r[1])]) for r in _tabbed(raw, "ProductSubcategory")}
    products = []
    for r in _tabbed(raw, "Product"):
        sub, cat = subcategory.get(_int(r[18]), (None, "Not for sale"))
        products.append((int(r[0]), r[1], cat, sub, round(float(r[9]), 2), round(float(r[8]), 2)))
    db.executemany("INSERT INTO products VALUES(?,?,?,?,?,?)", products)

    vendors = {int(r[0]): (int(r[0]), r[2], int(r[3]), int(r[4]), int(r[5])) for r in _tabbed(raw, "Vendor")}
    db.executemany("INSERT INTO vendors VALUES(?,?,?,?,?)", vendors.values())
    status = {1: "pending", 2: "approved", 3: "rejected", 4: "complete"}
    db.executemany("INSERT INTO purchase_orders VALUES(?,?,?,?,?)",
                   [(int(r[0]), r[6][:10], int(r[4]), status[int(r[2])], round(float(r[11]), 2)) for r in _tabbed(raw, "PurchaseOrderHeader")])

    texts = json.loads((SPEC / "synthetic_texts.json").read_text(encoding="utf-8"))
    by_name = {}
    for cid, name, _type, terr, *_ in customers:
        by_name.setdefault(name, (cid, terr))
    db.executemany("INSERT INTO customer_notes VALUES(?,?,?,?,?,?)",
                   [(i, by_name[n["customer"]][0], n["customer"], by_name[n["customer"]][1], n["date"], n["note"])
                    for i, n in enumerate(texts["customer_notes"], 1)])
    vendor_id = {v[1]: v[0] for v in vendors.values()}
    db.executemany("INSERT INTO vendor_notes VALUES(?,?,?,?,?)",
                   [(i, vendor_id[n["vendor"]], n["vendor"], n["date"], n["note"]) for i, n in enumerate(texts["vendor_notes"], 1)])
    db.executemany("INSERT INTO applicants VALUES(?,?,?,?,?)",
                   [(i, a["name"], a["position"], a["date"], a["summary"]) for i, a in enumerate(texts["applicants"], 1)])
    db.commit()
    db.execute("PRAGMA journal_mode=DELETE")
    counts = {t: db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables(db)}
    db.close()
    return counts


def tables(db: sqlite3.Connection) -> list[str]:
    return [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid")]


def checks(path: Path) -> dict:
    """Relations between tables that the permissions and the questions rely on."""
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    one = lambda q: db.execute(q).fetchone()[0]  # noqa: E731
    out = {
        "orders_without_customer": one("SELECT COUNT(*) FROM orders o LEFT JOIN customers c USING(customer_id) WHERE c.customer_id IS NULL"),
        "orders_whose_territory_differs_from_the_customer": one(
            "SELECT COUNT(*) FROM orders o JOIN customers c USING(customer_id) WHERE o.territory <> c.territory"),
        "orders_whose_lines_do_not_add_up_to_the_subtotal": one(
            "SELECT COUNT(*) FROM (SELECT o.order_id FROM orders o JOIN order_lines l USING(order_id) GROUP BY o.order_id "
            "HAVING ABS(SUM(l.line_total) - o.subtotal) > 0.01 * COUNT(*) + 0.01)"),
        "order_lines_without_order": one("SELECT COUNT(*) FROM order_lines l LEFT JOIN orders o USING(order_id) WHERE o.order_id IS NULL"),
        "order_lines_without_product": one("SELECT COUNT(*) FROM order_lines l LEFT JOIN products p USING(product_id) WHERE p.product_id IS NULL"),
        "employees_without_payroll": one("SELECT COUNT(*) FROM employees e LEFT JOIN payroll p USING(employee_id) WHERE p.employee_id IS NULL"),
        "sales_team_orders": one("SELECT COUNT(*) FROM orders WHERE sales_person_id IS NOT NULL"),
        "sales_team_orders_outside_the_seller_territory": one(
            "SELECT COUNT(*) FROM orders o JOIN sales_people s ON s.employee_id = o.sales_person_id WHERE s.territory IS NOT o.territory"),
        "job_titles": one("SELECT COUNT(DISTINCT job_title) FROM employees"),
    }
    db.close()
    return out
