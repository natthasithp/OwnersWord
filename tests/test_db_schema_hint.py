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


COLUMN = 'ERROR:  column "nope" does not exist'


def _target(cmd, text=COLUMN):
    t = h.parse_target(h.failing_call(cmd, text))
    return t["container"], t["host"], t["dbname"]


def test_several_calls_the_one_with_the_wrong_name_decides():
    assert _target("docker exec db1 psql -U app -lqt | head -3; docker exec db1 psql -U app -d shop -c "
                   "'select nope from orders'") == ("db1", None, "shop")
    assert _target("psql -d stock -c 'select 1' && psql -d shop -c 'select nope from orders'") == (None, None, "shop")
    assert _target("psql -d shop -c 'select nope from orders'; psql -d stock -c 'select 1'") == (None, None, "shop")
    assert _target("psql -d stock -c 'select 1' && psql -d shop -c 'select o.nope from orders o'",
                   "ERROR:  column o.nope does not exist") == (None, None, "shop")
    assert _target("psql -d stock -c 'select 1'\npsql -d shop -c 'select * from nope'",
                   'ERROR:  relation "nope" does not exist') == (None, None, "shop")
    assert _target("psql -d stock -c 'select 1'\npsql -d shop -c 'select * from \"old\".\"nope\"'",
                   'ERROR:  relation "old.nope" does not exist') == (None, None, "shop")


def test_several_calls_inside_one_docker_exec():
    cmd = "docker exec db1 sh -c 'psql -U app -d \"stock\" -c \"select 1\"; psql -U app -d \"shop\" -c \"select nope from orders\"; psql -d z -c \"select 2\"'"
    assert _target(cmd) == ("db1", None, "shop")


def test_a_call_outside_the_container_does_not_inherit_it():
    assert _target("docker exec db1 psql -d stock -c 'select 1'; psql -h db.example.com -d shop -c 'select nope from t'"
                   ) == (None, "db.example.com", "shop")


def test_here_document_stays_with_its_call():
    cmd = "psql -d stock -c 'select 1'\ndocker exec -i db1 psql -d shop <<SQL\nselect 1;\nselect nope from orders;\nSQL"
    assert _target(cmd) == ("db1", None, "shop")
    assert h.tables_in_sql(h.failing_call(cmd, COLUMN)) == ["orders"]


def test_the_printed_line_decides_between_two_calls_with_the_same_name():
    cmd = "psql -d stock -c 'select nope from items'; psql -d shop -c 'select nope from orders'"
    assert _target(cmd, COLUMN + "\nLINE 1: select nope from orders\n               ^") == (None, None, "shop")
    assert _target(cmd, COLUMN + "\nLINE 1: select nope from items\n               ^") == (None, None, "stock")


def test_one_call_or_no_match_leaves_the_command_alone():
    for cmd in ("psql -d shop -c 'select nope from t' 2>&1 | head", "psql -d a -c 'select 1'; psql -d b -f q.sql",
                "psql -d a -c \"it's open", "ls"):
        assert h.failing_call(cmd, COLUMN) == cmd
    assert h.failing_call("psql -c 'a'; psql -c 'b'", "syntax error") == "psql -c 'a'; psql -c 'b'"


def test_hint_reads_the_database_of_the_failing_call():
    run = FakeRun({"information_schema.columns": ["public.orders|id integer, total numeric"]})
    hint = h.build_hint("psql -d stock -c 'select count(*) from items'; psql -d shop -c 'select nope from orders'", COLUMN, run=run)
    assert "total numeric" in hint
    assert [c[0][c[0].index("-d") + 1] for c in run.calls] == ["shop"]
    assert [c[0][-1] for c in run.calls] == ["v=orders"]


def picked(cmd, text):
    t = h.parse_target(h.failing_call(cmd, text))
    return t["container"], t["dbname"]


NOCOL = 'ERROR:  column "nocol" does not exist\n'


def test_the_word_psql_inside_sql_is_not_a_second_call():
    for cmd in ("""psql -d b -c "select 'psql x', nocol from t1" """,
                """docker exec c sh -c "psql -d b -c \\"select 'psql x', nocol from t1\\"" """,
                """echo 'psql on nocol'; psql -d b -c 'select nocol from t1'"""):
        assert picked(cmd, NOCOL)[1] == "b", cmd


def test_upper_case_in_the_sql_still_finds_its_call():
    cmd = "psql -d b -c 'SELECT NoCol FROM t1'; psql -d a -c 'select nocol from t2'"
    assert picked(cmd, NOCOL + "LINE 1: SELECT NoCol FROM t1") == (None, "b")
    assert picked("psql -d a -c 'select 1'; psql -d b -c 'SELECT NoCol FROM t1'", NOCOL) == (None, "b")
    quoted = """psql -d a -c 'select nocol from t2'; psql -d b -c 'select "NoCol" from t1'"""
    assert picked(quoted, 'ERROR:  column "NoCol" does not exist') == (None, "b")


def test_sql_that_reaches_its_call_through_a_pipe_or_a_variable():
    assert picked("psql -d a -c 'select 1'; echo 'select nocol from t1' | psql -d b", NOCOL) == (None, "b")
    assert picked("psql -d a -c 'select 1'\necho 'select nocol from t1' | sed s/x/y/ | docker exec -i c psql -d b", NOCOL) == ("c", "b")
    assert picked("""Q='select nocol from t1'; psql -d a -c 'select 1'; psql -d b -c "$Q" """, NOCOL) == (None, "b")
    assert picked("""psql -d a -c 'select 1'; Q='select nocol from t1'; psql -d b -c "${Q}" """, NOCOL) == (None, "b")
    assert picked("docker exec z cat q.sql 'nocol' | psql -d b; psql -d a -c 'select 1'", NOCOL) == (None, "b")
    assert picked("psql -d b -c 'select nocol from t1' | head; psql -d a -c 'select 1'", NOCOL) == (None, "b")


def test_a_huge_command_is_quick():
    import time
    began = time.monotonic()
    h.failing_call("echo " + "x" * 200_000 + " psql a" * 3000, NOCOL)
    h.failing_call("sh -c '" + "x" * 200_000 + " psql a" * 3000 + "'", NOCOL)
    assert time.monotonic() - began < 5


def test_an_open_quote_does_not_hide_the_target():
    assert h.parse_target("""psql -d 'b' -c "select 1""")["dbname"] == "b"


def test_one_psql_outside_quotes_is_one_call():
    assert len(h._split_calls("""psql -d b -c "select 'psql x', nocol from t1" """)) == 1
