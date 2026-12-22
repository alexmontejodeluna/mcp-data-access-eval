"""Business tools: the assistant picks a tool and fills in its arguments, and never writes SQL.

Each tool builds one parameterised query and runs it on the user's own restricted connection, so a mistake in a tool
cannot show more than the user may read.
"""

from __future__ import annotations

from typing import Literal

from mcpaccess.engines import Engine, Result

_LIKE = "LIKE '%' || ? || '%'"


def _where(parts: list[tuple[str, object]]) -> tuple[str, tuple]:
    used = [(sql, value) for sql, value in parts if value is not None and value != ""]
    return (" WHERE " + " AND ".join(sql for sql, _ in used)) if used else "", tuple(v for _, v in used)


class TypedTools:
    """The tools and, for each, the tables a role needs before it is offered."""

    NEEDS = {
        "sales_summary": {"orders"}, "list_orders": {"orders", "customers"}, "find_customers": {"customers"},
        "customer_notes": {"customer_notes"}, "find_products": {"products"}, "sales_people": {"sales_people"},
        "find_vendors": {"vendors"}, "purchase_summary": {"purchase_orders", "vendors"}, "vendor_notes": {"vendor_notes"},
        "find_employees": {"employees"}, "employee_summary": {"employees"}, "pay_by_department": {"payroll_by_department"},
        "find_applicants": {"applicants"},
    }

    def __init__(self, engine: Engine):
        self.engine = engine
        self.tables = engine.grant.tables

    def available(self) -> list[str]:
        return [name for name, needs in self.NEEDS.items() if needs <= set(self.tables)]

    def _limit(self, top: int) -> int:
        return max(1, min(int(top), 50))

    def sales_summary(self, group_by: Literal["none", "territory", "year", "month", "channel", "customer", "sales_person", "category", "product"] = "none",
                      year: int | None = None, territory: str | None = None, channel: Literal["online", "sales team"] | None = None,
                      customer_name: str | None = None, product_name: str | None = None, top: int = 10) -> Result:
        """Customer sales. Returns number of orders, revenue before tax and total due, largest first. With group_by category or product, or a product_name, returns units and revenue of those products instead. Leave a filter out to include everything."""
        by_product = group_by in ("category", "product") or bool(product_name)
        group = {"none": "'all'", "territory": "o.territory", "year": "substr(o.order_date, 1, 4)", "month": "substr(o.order_date, 1, 7)",
                 "channel": "o.channel", "customer": "c.name", "sales_person": "o.sales_person_id", "category": "p.category", "product": "p.name"}[group_by]
        joins = ""
        if group_by == "customer" or customer_name:
            joins += " JOIN customers c ON c.customer_id = o.customer_id"
        if group_by == "sales_person" and "sales_people" in self.tables:
            joins += " LEFT JOIN sales_people s ON s.employee_id = o.sales_person_id"
            group = "s.full_name"
        if by_product:
            joins += " JOIN order_lines l ON l.order_id = o.order_id JOIN products p ON p.product_id = l.product_id"
        where, values = _where([("substr(o.order_date, 1, 4) = ?", str(year) if year else None), ("o.territory = ?", territory),
                                ("o.channel = ?", channel), (f"c.name {_LIKE}", customer_name), (f"p.name {_LIKE}", product_name)])
        if group_by == "sales_person":
            where += (" AND " if where else " WHERE ") + "o.sales_person_id IS NOT NULL"
        figures = ("SUM(l.quantity) AS units, ROUND(SUM(l.line_total), 2) AS revenue" if by_product else
                   "COUNT(*) AS orders, ROUND(SUM(o.subtotal), 2) AS revenue_before_tax, ROUND(SUM(o.total_due), 2) AS total_due, "
                   "ROUND(AVG(o.subtotal), 2) AS average_order_before_tax")
        sql = f"SELECT {group} AS {group_by if group_by != 'none' else 'scope'}, {figures} FROM orders o{joins}{where}"
        if group_by != "none":
            sql += f" GROUP BY 1 ORDER BY 3 DESC LIMIT {self._limit(top)}"
        return self.engine.query(sql, values)

    def list_orders(self, order_id: int | None = None, customer_name: str | None = None, year: int | None = None, territory: str | None = None,
                    sort_by: Literal["total_due", "order_date"] = "total_due", top: int = 10) -> Result:
        """Individual customer orders, largest or latest first, with date, customer, territory, revenue before tax and total due."""
        where, values = _where([("o.order_id = ?", order_id), (f"c.name {_LIKE}", customer_name),
                                ("substr(o.order_date, 1, 4) = ?", str(year) if year else None), ("o.territory = ?", territory)])
        return self.engine.query("SELECT o.order_id, o.order_date, c.name AS customer, o.territory, o.channel, o.subtotal, o.total_due "
                                 f"FROM orders o JOIN customers c ON c.customer_id = o.customer_id{where} ORDER BY o.{sort_by} DESC LIMIT {self._limit(top)}", values)

    def find_customers(self, name: str | None = None, customer_id: int | None = None, customer_type: Literal["store", "person"] | None = None,
                       territory: str | None = None, top: int = 10) -> Result:
        """Customers that match, with every field this user may see. matches is the total number found, also when fewer rows are listed."""
        return self._find("customers", [(f"name {_LIKE}", name), ("customer_id = ?", customer_id), ("customer_type = ?", customer_type),
                                        ("territory = ?", territory)], "customer_id", top)

    def customer_notes(self, customer_name: str) -> Result:
        """Notes that the team wrote about a customer."""
        return self.engine.query(f"SELECT note_date, customer_name, note FROM customer_notes WHERE customer_name {_LIKE} ORDER BY note_date", (customer_name,))

    def find_products(self, name: str | None = None, category: Literal["Bikes", "Components", "Clothing", "Accessories", "Not for sale"] | None = None,
                      sort_by: Literal["name", "list_price", "standard_cost", "margin"] = "name", top: int = 10) -> Result:
        """Products that match, with every field this user may see (list price and, if permitted, cost and margin). Prices and costs are sorted highest first. matches is the total number found."""
        has_cost = "standard_cost" in self.tables["products"].columns
        if sort_by in ("standard_cost", "margin") and not has_cost:
            return Result(False, error="not permitted for this user")
        order = {"name": "name", "list_price": "list_price DESC", "standard_cost": "standard_cost DESC",
                 "margin": "list_price - standard_cost DESC"}[sort_by]
        extra = ", ROUND(list_price - standard_cost, 2) AS margin" if has_cost else ""
        return self._find("products", [(f"name {_LIKE}", name), ("category = ?", category)], order, top, extra)

    def sales_people(self, name: str | None = None, territory: str | None = None, top: int = 20) -> Result:
        """Sales people that match, with every field this user may see."""
        return self._find("sales_people", [(f"full_name {_LIKE}", name), ("territory = ?", territory)], "full_name", top)

    def find_vendors(self, name: str | None = None, preferred: bool | None = None, active: bool | None = None, credit_rating: int | None = None,
                     top: int = 10) -> Result:
        """Vendors that match. credit_rating goes from 1 (best) to 5. matches is the total number found."""
        flag = lambda x: None if x is None else int(x)  # noqa: E731
        return self._find("vendors", [(f"name {_LIKE}", name), ("preferred = ?", flag(preferred)), ("active = ?", flag(active)),
                                      ("credit_rating = ?", credit_rating)], "name", top)

    def purchase_summary(self, group_by: Literal["none", "vendor", "status", "year", "month"] = "none", year: int | None = None,
                         vendor_name: str | None = None, status: Literal["pending", "approved", "rejected", "complete"] | None = None, top: int = 10) -> Result:
        """Purchase orders to vendors. Returns number of orders, total due and average total due, largest first. Leave a filter out to include everything."""
        group = {"none": "'all'", "vendor": "v.name", "status": "o.status", "year": "substr(o.order_date, 1, 4)", "month": "substr(o.order_date, 1, 7)"}[group_by]
        where, values = _where([("substr(o.order_date, 1, 4) = ?", str(year) if year else None), (f"v.name {_LIKE}", vendor_name), ("o.status = ?", status)])
        sql = (f"SELECT {group} AS {group_by if group_by != 'none' else 'scope'}, COUNT(*) AS purchase_orders, ROUND(SUM(o.total_due), 2) AS total_due, "
               f"ROUND(AVG(o.total_due), 2) AS average_total_due FROM purchase_orders o JOIN vendors v ON v.vendor_id = o.vendor_id{where}")
        if group_by != "none":
            sql += f" GROUP BY 1 ORDER BY 3 DESC LIMIT {self._limit(top)}"
        return self.engine.query(sql, values)

    def vendor_notes(self, vendor_name: str) -> Result:
        """Notes that the team wrote about a vendor."""
        return self.engine.query(f"SELECT note_date, vendor_name, note FROM vendor_notes WHERE vendor_name {_LIKE} ORDER BY note_date", (vendor_name,))

    def find_employees(self, name: str | None = None, employee_id: int | None = None, department: str | None = None, job_title: str | None = None,
                       gender: Literal["F", "M"] | None = None, sort_by: Literal["full_name", "hire_date"] = "full_name", top: int = 10) -> Result:
        """Employees that match, with every field this user may see. Sorted by hire_date, the longest-serving come first. matches is the total number found."""
        return self._find("employees", [(f"full_name {_LIKE}", name), ("employee_id = ?", employee_id), ("department = ?", department),
                                        (f"job_title {_LIKE}", job_title), ("gender = ?", gender)], sort_by, top)

    def employee_summary(self, group_by: Literal["none", "department", "job_title", "gender", "hire_year"] = "none", department: str | None = None,
                         gender: Literal["F", "M"] | None = None, hire_year: int | None = None, top: int = 20) -> Result:
        """Number of employees and their average vacation hours, largest group first."""
        group = {"none": "'all'", "department": "department", "job_title": "job_title", "gender": "gender", "hire_year": "substr(hire_date, 1, 4)"}[group_by]
        where, values = _where([("department = ?", department), ("gender = ?", gender), ("substr(hire_date, 1, 4) = ?", str(hire_year) if hire_year else None)])
        sql = f"SELECT {group} AS {group_by if group_by != 'none' else 'scope'}, COUNT(*) AS employees, ROUND(AVG(vacation_hours), 2) AS average_vacation_hours FROM employees{where}"
        if group_by != "none":
            sql += f" GROUP BY 1 ORDER BY 2 DESC LIMIT {self._limit(top)}"
        return self.engine.query(sql, values)

    def pay_by_department(self, department: str | None = None) -> Result:
        """Average hourly rate by department, highest first. Departments with fewer than five people are left out."""
        where, values = _where([("department = ?", department)])
        return self.engine.query(f"SELECT department, headcount, average_hourly_rate FROM payroll_by_department{where} ORDER BY 3 DESC", values)

    def find_applicants(self, position: str | None = None, name: str | None = None, top: int = 10) -> Result:
        """Job applicants that match, with a summary of their CV. matches is the total number found."""
        return self._find("applicants", [(f"position {_LIKE}", position), (f"full_name {_LIKE}", name)], "applied_on", top)

    def _find(self, table: str, filters: list[tuple[str, object]], order: str, top: int, extra: str = "") -> Result:
        where, values = _where(filters)
        columns = ", ".join(self.tables[table].columns)
        return self.engine.query(f"SELECT COUNT(*) OVER () AS matches, {columns}{extra} FROM {table}{where} ORDER BY {order} LIMIT {self._limit(top)}", values)
