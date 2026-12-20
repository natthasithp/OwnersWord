# SPDX-License-Identifier: MIT
from ownersword.hooks import db_schema_hint as h


def test_parse_target_docker_and_flags():
    t = h.parse_target("docker exec -i -e PGPASSWORD=x db1 psql -U app -d shop -c 'select 1'")
    assert t == {"container": "db1", "host": None, "port": None, "user": "app", "dbname": "shop"}


def test_parse_target_long_and_attached_flags():
    t = h.parse_target("psql --host=127.0.0.1 -p5433 --username app --dbname=shop -c 'select 1'")
    assert t == {"container": None, "host": "127.0.0.1", "port": "5433", "user": "app", "dbname": "shop"}


def test_parse_target_drops_unsafe_values():
    t = h.parse_target('psql -U "$DB_USER" -d "shop;rm" -h localhost')
    assert t["user"] is None and t["dbname"] is None and t["host"] == "localhost"


def test_parse_target_without_psql():
    assert h.parse_target("ls -la")["container"] is None


def test_psql_argv():
    argv = h.psql_argv({"container": "db1", "host": None, "port": None, "user": "app", "dbname": "shop"})
    assert argv == ["docker", "exec", "-i", "db1", "psql", "-U", "app", "-d", "shop", "-AtqX", "-v", "ON_ERROR_STOP=1"]
    assert h.psql_argv({})[:1] == ["psql"]


def test_tables_in_sql():
    sql = ('SELECT o.id FROM orders o JOIN public."order_lines" l ON l.order_id = o.id '
           "JOIN LATERAL unnest(o.tags) t ON true WHERE o.id IN (SELECT id FROM orders)")
    assert h.tables_in_sql(sql) == ["orders", "order_lines"]
    assert h.tables_in_sql("UPDATE stock SET qty = 0; INSERT INTO audit_log VALUES (1)") == ["stock", "audit_log"]


def test_close_tables():
    rows = [("public", "customers"), ("public", "customer_contacts"), ("sales", "orders"), ("public", "Invoices")]
    near = h.close_tables("customer", rows)
    assert "customers" in near and "customer_contacts" in near and "sales.orders" not in near
    assert h.close_tables("invoice", rows) == ['"Invoices"']


class FakeRun:
    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def __call__(self, argv, sql):
        self.calls.append((argv, sql))
        for key, lines in self.answers.items():
            if key in sql:
                return lines
        return []


def test_hint_for_missing_column():
    run = FakeRun({"information_schema.columns": ["public.orders|id integer, customer_id integer, total numeric"]})
    cmd = "docker exec db1 psql -U app -d shop -c 'SELECT customer FROM orders'"
    hint = h.build_hint(cmd, 'ERROR:  column "customer" does not exist', run=run)
    assert 'no column "customer"' in hint and "customer_id integer" in hint
    argv, sql = run.calls[0]
    assert argv[-2:] == ["-v", "v=orders"] and ":'v'" in sql and "orders" not in sql


def test_hint_for_missing_relation():
    run = FakeRun({"information_schema.tables": ["public|orders", "public|order_lines", "public|users"]})
    hint = h.build_hint("psql -c 'select * from order'", 'ERROR:  relation "order" does not exist', run=run)
    assert "close matches" in hint and "orders" in hint and "users" not in hint


def test_hint_for_relation_with_nothing_close():
    run = FakeRun({"information_schema.tables": ["public|users"]})
    hint = h.build_hint("psql -c 'select * from ledger'", 'relation "ledger" does not exist', run=run)
    assert "nothing close" in hint


def test_no_hint_cases():
    run = FakeRun({})
    assert h.build_hint("ls", 'relation "x" does not exist', run=run) is None
    assert h.build_hint("psql -c 'select 1'", "syntax error", run=run) is None
    assert h.build_hint("psql -c 'select nope from t'", 'column "nope" does not exist', run=run) is None
    assert run.calls and all(c[1] == h.COLUMNS_SQL for c in run.calls)


def test_output_text_by_event():
    assert h._output_text({"hook_event_name": "PostToolUseFailure", "error": "boom"}) == "boom"
    assert "err" in h._output_text({"tool_response": {"stdout": "out", "stderr": "err"}})
