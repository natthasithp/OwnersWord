# SPDX-License-Identifier: MIT
"""Options of the two helper hooks; every one is off by default."""
import os

import pytest

from ownersword.hooks import compact_carry, db_schema_hint


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in list(os.environ):
        if k.startswith(("COMPACT_CARRY_", "DB_SCHEMA_HINT_")):
            monkeypatch.delenv(k)


# ── compact_carry: references from tool calls, counted commands ──
def _tool(name, inp):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t", "name": name, "input": inp}]}}


def test_carry_refs_from_tools(monkeypatch):
    rows = [_tool("mcp__crm__update_ticket", {"ticket_id": 812}), _tool("get_ticket", {"ticket_id": "812"}),
            _tool("other", {"ticket_id": 5})]
    assert compact_carry.facts(rows)["refs"] == []
    monkeypatch.setenv("COMPACT_CARRY_REF_TOOLS", "update_ticket:ticket_id, get_ticket:ticket_id")
    assert compact_carry.facts(rows)["refs"] == ["812"]


def test_carry_counts_commands(monkeypatch):
    rows = [_tool("Bash", {"command": "bash deploy.sh --wait"}), _tool("Bash", {"command": "cat <<E > n\nbash deploy.sh\nE"})]
    assert "deploys" not in compact_carry.render(compact_carry.facts(rows))
    monkeypatch.setenv("COMPACT_CARRY_COUNT_RE", r"\bbash deploy\.sh\b")
    monkeypatch.setenv("COMPACT_CARRY_COUNT_LABEL", "deploys run")
    f = compact_carry.facts(rows)
    assert f["count"] == 1
    assert "- deploys run: 1" in compact_carry.render(f)


# ── db_schema_hint: defaults, nested shells, other databases, catalogue role ──
def test_db_target_defaults_and_nested(monkeypatch):
    t = db_schema_hint.parse_target("docker exec pg sh -c 'psql -U \"$U\" -d shop -c \"select 1\"'")
    assert (t["container"], t["user"], t["dbname"]) == ("pg", None, "shop")
    monkeypatch.setenv("DB_SCHEMA_HINT_CONTAINER", "pg0")
    monkeypatch.setenv("DB_SCHEMA_HINT_USER", "owner")
    monkeypatch.setenv("DB_SCHEMA_HINT_DBNAME", "main")
    t = db_schema_hint.parse_target('P="docker exec $C psql -U $U"; $P -c "select 1"')
    assert (t["container"], t["user"], t["dbname"]) == ("pg0", "owner", "main")
    t = db_schema_hint.parse_target("psql -h db1 -d shop -c 'select 1'")
    assert t["container"] is None                                        # an explicit host is never moved into a container


def _runner(tables):
    """tables: {db: [(schema, table)]} · records the role each call used"""
    calls = []

    def run(argv, sql):
        db = argv[argv.index("-d") + 1] if "-d" in argv else "main"
        calls.append((argv[argv.index("-U") + 1] if "-U" in argv else None, db))
        if "pg_database" in sql:
            return list(tables)
        if "string_agg" in sql:
            v = [a for a in argv if a.startswith("v=")][0][2:]
            return ["%s.%s|id bigint, total numeric" % (s, t) for s, t in tables[db] if t == v]
        return ["%s|%s" % x for x in tables[db]]
    return run, calls


def test_db_other_databases(monkeypatch):
    run, _ = _runner({"main": [("public", "orders")], "logs": [("public", "SpendLogs")]})
    cmd, err = "psql -d main -c 'select 1 from \"SpendLogs\"'", 'relation "SpendLogs" does not exist'
    assert "logs" not in db_schema_hint.build_hint(cmd, err, run)
    monkeypatch.setenv("DB_SCHEMA_HINT_ALL_DBS", "1")
    h = db_schema_hint.build_hint(cmd, err, run)
    assert 'database logs: "SpendLogs"' in h


def test_db_catalogue_role_says_table_exists(monkeypatch):
    run, calls = _runner({"main": [("public", "orders")]})
    monkeypatch.setenv("DB_SCHEMA_HINT_CATALOG_USER", "owner")
    h = db_schema_hint.build_hint("psql -U narrow_ro -d main -c 'select 1 from orders'", 'relation "orders" does not exist', run)
    assert "EXISTS" in h and "narrow_ro" in h and "public.orders" in h
    assert {u for u, _ in calls} == {"owner"}


def test_db_column_error_with_missing_table(monkeypatch):
    run, _ = _runner({"main": [("public", "orders")]})
    monkeypatch.setenv("DB_SCHEMA_HINT_NOT_FOUND", "it may live in the ERP")
    h = db_schema_hint.build_hint("psql -d main -c 'select x from order_lines_zzz'", 'column "x" does not exist', run)
    assert "order_lines_zzz" in h and "orders" in h
    h = db_schema_hint.build_hint("psql -d main -c 'select x from qqq'", 'column "x" does not exist', run)
    assert "qqq" in h and "it may live in the ERP" in h


def test_db_loopback_host_inside_a_container_uses_the_socket():
    t = db_schema_hint.parse_target("docker exec pg psql -h localhost -U u -d shop -c 'select 1'")
    assert (t["container"], t["host"]) == ("pg", None)            # over TCP the lookup would need a password
    assert db_schema_hint.parse_target("docker exec pg psql -h db2 -U u -d shop")["host"] == "db2"
    assert db_schema_hint.parse_target("psql -h localhost -U u -d shop")["host"] == "localhost"
