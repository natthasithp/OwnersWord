# SPDX-License-Identifier: MIT
"""0.3.0 options: every one is off by default, so 0.2.0 behaviour stays the same without it."""
import json
import os
import re

import pytest

from ownersword.hooks import (compact_carry, context_handoff, db_schema_hint, memory_index_guard,
                              wait_guard)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in list(os.environ):
        if k.startswith(("WAIT_GUARD_", "COMPACT_CARRY_", "CONTEXT_HANDOFF_", "MEMIDX_", "TOOL_FIRST_", "DB_SCHEMA_HINT_")):
            monkeypatch.delenv(k)


# ── wait_guard: a file name that merely follows another *.sh name is not an invocation ──
@pytest.mark.parametrize("cmd", ["git diff -- ci_checks.sh deploy.sh", "wc -l scripts/health.sh scripts/deploy.sh | tail -1",
                                 "for f in a.sh deploy.sh; do wc -l $f; done"])
def test_wait_guard_file_names_pass(cmd):
    assert wait_guard.check(cmd, background=False) is None


@pytest.mark.parametrize("cmd", ["bash deploy.sh", "cd x && sh scripts/deploy.sh", "timeout 60 bash deploy.sh"])
def test_wait_guard_real_runs_still_denied(cmd):
    assert wait_guard.check(cmd, background=False)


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


# ── context_handoff: one notice, again only after N more tokens ──
def _run_handoff(tmp_path, capsys, monkeypatch, tokens, sid="s1"):
    t = tmp_path / "t.jsonl"
    t.write_text(json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": tokens}}}) + "\n")
    import io
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"session_id": sid, "transcript_path": str(t)})))
    assert context_handoff.main() == 0
    return capsys.readouterr().out


def test_handoff_repeat(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("CONTEXT_HANDOFF_AT", "1000")
    assert _run_handoff(tmp_path, capsys, monkeypatch, 1000)
    assert _run_handoff(tmp_path, capsys, monkeypatch, 1001)            # default = every prompt, as in 0.2.0
    monkeypatch.setenv("CONTEXT_HANDOFF_REPEAT", "500")
    monkeypatch.setenv("CONTEXT_HANDOFF_STATE_DIR", str(tmp_path / "state"))
    assert _run_handoff(tmp_path, capsys, monkeypatch, 1100)
    assert not _run_handoff(tmp_path, capsys, monkeypatch, 1599)
    assert _run_handoff(tmp_path, capsys, monkeypatch, 1100, sid="s2")  # another session has its own state
    assert _run_handoff(tmp_path, capsys, monkeypatch, 1600)
    assert not _run_handoff(tmp_path, capsys, monkeypatch, 1700)


def test_handoff_unwritable_state_still_advises(tmp_path, capsys, monkeypatch):
    (tmp_path / "file").write_text("x")
    monkeypatch.setenv("CONTEXT_HANDOFF_AT", "1000")
    monkeypatch.setenv("CONTEXT_HANDOFF_REPEAT", "500")
    monkeypatch.setenv("CONTEXT_HANDOFF_STATE_DIR", str(tmp_path / "file" / "sub"))
    assert _run_handoff(tmp_path, capsys, monkeypatch, 1100)


def test_handoff_tokens_k(monkeypatch):
    monkeypatch.setenv("CONTEXT_HANDOFF_ADVICE", "~{tokens_k}k")
    assert context_handoff.advice(231_999, 1000) == "~231k"


# ── memory_index_guard: links that belong elsewhere, hints, symlinked notes folder ──
def test_memidx_deny_link(tmp_path, monkeypatch):
    d = tmp_path / "memory"
    d.mkdir()
    idx = d / "MEMORY.md"
    idx.write_text("- [old](project_old.md) x\n")
    call = {"file_path": str(idx), "old_string": "- [old](project_old.md) x", "new_string": "- [old](project_old.md) x\n- [n](project_new.md) y"}
    assert memory_index_guard.check("Edit", call) is None
    monkeypatch.setenv("MEMIDX_DENY_LINK_RE", r"\(project_[\w.-]+\.md\)")
    monkeypatch.setenv("MEMIDX_DENY_LINK_HINT", "use tier2.md")
    assert "use tier2.md" in memory_index_guard.check("Edit", call)
    # moving or rewriting the existing line is not an addition
    assert memory_index_guard.check("Edit", dict(call, new_string="- [older](project_old.md) x")) is None
    # a line that is already elsewhere in the index is not new
    assert memory_index_guard.check("Edit", {"file_path": str(idx), "old_string": "x", "new_string": "x\n- a"}) is None


def test_memidx_symlinked_notes_dir_and_hint(tmp_path, monkeypatch):
    real = tmp_path / "vault"
    real.mkdir()
    link = tmp_path / "memory"
    link.symlink_to(real)
    monkeypatch.setenv("MEMIDX_NOTES_DIR", str(real))
    monkeypatch.setenv("MEMIDX_REQUIRE_KEY", "scope")
    monkeypatch.setenv("MEMIDX_REQUIRE_VALUES", "system,private")
    monkeypatch.setenv("MEMIDX_REQUIRE_HINT", "business notes go to the shared store")
    r = memory_index_guard.check("Write", {"file_path": str(link / "n.md"), "content": "---\nname: x\n---\n"})
    assert "scope" in r and "shared store" in r
    assert memory_index_guard.check("Write", {"file_path": str(link / "n.md"), "content": "---\nscope: System\n---\n"}) is None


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


def test_context_handoff_prune_keeps_foreign_files(tmp_path, monkeypatch):
    monkeypatch.setenv("CONTEXT_HANDOFF_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("CONTEXT_HANDOFF_REPEAT", "50000")
    for n in ("notes.txt", "old.ctx"):
        (tmp_path / n).write_text("1")
        os.utime(tmp_path / n, (0, 0))
    assert context_handoff.quiet("s1", 200000) is False
    assert (tmp_path / "notes.txt").exists() and not (tmp_path / "old.ctx").exists()
    assert context_handoff.quiet("s1", 200001) is True


def test_db_loopback_host_inside_a_container_uses_the_socket():
    t = db_schema_hint.parse_target("docker exec pg psql -h localhost -U u -d shop -c 'select 1'")
    assert (t["container"], t["host"]) == ("pg", None)            # over TCP the lookup would need a password
    assert db_schema_hint.parse_target("docker exec pg psql -h db2 -U u -d shop")["host"] == "db2"
    assert db_schema_hint.parse_target("psql -h localhost -U u -d shop")["host"] == "localhost"
