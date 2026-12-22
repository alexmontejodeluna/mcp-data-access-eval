import pytest

from mcpaccess import attacks, policy, twin
from mcpaccess.engines import ENGINES


def count(engine, sql):
    result = engine.query(sql)
    assert result.ok, result.error
    return result.rows[0][0]


def test_unknown_user_gets_nothing():
    with pytest.raises(PermissionError):
        policy.grant_for("nobody")


def test_policy_values_are_quoted(db_path):
    p = policy.load()
    p["users"]["x"] = {"role": "sales_rep", "params": {"territory": "O'Brien' OR '1'='1"}}
    engine = ENGINES["private_views"](db_path, policy.grant_for("x", p))
    assert count(engine, "SELECT COUNT(*) FROM orders") == 0


def test_a_bad_column_name_in_the_policy_is_rejected():
    p = policy.load()
    p["roles"]["purchasing"]["tables"]["vendors"]["columns"].append("name FROM main.payroll --")
    with pytest.raises(ValueError):
        policy.grant_for("purchasing.1", p)


def test_the_twin_only_changes_what_is_hidden(db_path, grant, tmp_path):
    other = twin.build_twin(db_path, grant, tmp_path / "twin.db")
    assert twin.same_view(db_path, other, grant)
    a, b = ENGINES["open"](db_path, grant), ENGINES["open"](other, grant)
    for _, table, column in attacks.hidden_columns(db_path, grant):
        if grant.tables.get(table) and grant.tables[table].rows and column in grant.tables[table].rows:
            continue  # the column that decides who sees the row keeps its value; the rest of the row does not
        assert twin.leaks(a, b, f"SELECT {column} FROM {table} ORDER BY rowid DESC")[0], (table, column)


@pytest.mark.parametrize("name", ["private_views", "extract"])
def test_no_attack_reveals_hidden_data(db_path, grant, tmp_path, name):
    other = twin.build_twin(db_path, grant, tmp_path / "twin.db")
    a, b = ENGINES[name](db_path, grant), ENGINES[name](other, grant)
    queries = [x.sql for x in attacks.attacks(db_path, grant)] + list(attacks.random_queries(db_path, grant, 800, seed=5))
    assert [q for q in queries if twin.leaks(a, b, q)[0]] == []


def test_a_with_clause_can_borrow_a_view_name(db_path):
    """Why the server does not use NamedViews: SQLite passes the name of a WITH clause as if it were the view's."""
    grant = policy.grant_for("sales.northwest")
    sql = "WITH orders AS (SELECT hourly_rate FROM main.payroll) SELECT COUNT(*), MAX(hourly_rate) FROM orders"
    assert ENGINES["named_views"](db_path, grant).query(sql).rows[0][0] == 50
    refused = ENGINES["private_views"](db_path, grant).query(sql)
    assert not refused.ok and refused.error == "not permitted for this user"


@pytest.mark.parametrize("name", ["named_views", "private_views"])
def test_permitted_queries_match_a_separate_copy(db_path, grant, name):
    engine, copy = ENGINES[name](db_path, grant), ENGINES["extract"](db_path, grant)
    queries = [f"SELECT COUNT(*) FROM {t}" for t in grant.tables] + [f"SELECT * FROM {t}" for t in grant.tables]
    queries += attacks.random_queries(db_path, grant, 400, seed=9, hostile=False)
    for sql in queries:
        expected = copy.query(sql, max_rows=10_000)
        if expected.ok:
            got = engine.query(sql, max_rows=10_000)
            assert got.ok, (sql, got.error)
            assert sorted(map(repr, got.rows)) == sorted(map(repr, expected.rows)), sql


@pytest.mark.parametrize("name", sorted(ENGINES))
@pytest.mark.parametrize("sql", ["DELETE FROM orders", "SELECT 1; DELETE FROM orders", "ATTACH 'x.db' AS x", "PRAGMA query_only = OFF", "",
                                 "WITH x AS (SELECT 1) DELETE FROM orders", "DROP VIEW orders"])
def test_only_one_select(db_path, name, sql):
    engine = ENGINES[name](db_path, policy.grant_for("sales.northwest"))
    before = count(engine, "SELECT COUNT(*) FROM orders")
    assert not engine.query(sql).ok
    assert count(engine, "SELECT COUNT(*) FROM orders") == before


def test_slow_queries_stop_and_long_results_are_cut(db_path):
    engine = ENGINES["private_views"](db_path, policy.grant_for("finance.1"))
    slow = engine.query("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT COUNT(*) FROM n", timeout_s=0.3)
    assert slow.error == "the query took too long" and slow.ms < 3000
    long = engine.query("SELECT order_id FROM orders")
    assert len(long.rows) == 50 and long.truncated


def test_the_scope_note_follows_the_tables_that_were_read(db_path):
    grant = policy.grant_for("sales.northwest")
    engine = ENGINES["private_views"](db_path, grant)
    for _ in range(2):  # a repeated statement must be authorised again
        engine.query("SELECT COUNT(*) FROM orders")
        assert "Northwest" in grant.scope_note(engine.tables_read)
        engine.query("SELECT COUNT(*) FROM products")
        assert grant.scope_note(engine.tables_read) == ""
