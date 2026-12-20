# SPDX-License-Identifier: MIT
import pytest

from ownersword.bridge import Bridge, approve, fingerprint, render_preview, submit, substitute
from ownersword.send_gate import SendGate


def make_bridge():
    return Bridge(read_tools={"find_customer": lambda a: {"name": a["name"], "id": "C-1"}},
                  write_tools={"create_order", "create_invoice"},
                  never={"delete_order"})


def record(b):
    order = b.call("create_order", {"customer": "C-1", "qty": 5})
    inv = b.call("create_invoice", {"order": order["id"], "note": "for " + order["id"]})
    return order, inv


def test_reads_run_writes_record():
    b = make_bridge()
    assert b.call("find_customer", {"name": "Acme"}) == {"ok": True, "result": {"name": "Acme", "id": "C-1"}}
    order, inv = record(b)
    assert order["id"] == "PENDING-1" and inv["id"] == "PENDING-2" and order["recorded"]
    assert [c.tool for c in b.calls] == ["create_order", "create_invoice"]


def test_refusals():
    b = make_bridge()
    assert b.call("delete_order", {"id": 1})["error"] == "refused"
    assert b.call("drop_everything")["error"] == "unknown_tool"
    assert b.call("create_invoice", {"order": "PENDING-1"})["error"] == "unknown_placeholder"
    b.call("create_order", {"qty": 1})
    assert b.call("find_customer", {"name": "PENDING-1"})["error"] == "pending_reference"


def test_substitute_keeps_types():
    resolved = {"PENDING-1": 17}
    assert substitute({"order": "PENDING-1", "note": "for PENDING-1", "list": ["PENDING-1"]}, resolved) == \
        {"order": 17, "note": "for 17", "list": [17]}


def test_package_preview_and_fingerprint():
    b = make_bridge()
    record(b)
    pkg = b.package("Order for Acme")
    text = render_preview(pkg)
    assert text.startswith("Order for Acme") and "PENDING-2  create_invoice" in text
    assert pkg["fingerprint"] == fingerprint(b.calls)


@pytest.fixture
def gate(tmp_path):
    return SendGate(str(tmp_path / "g.db"), min_age_s=0)


def executors(log, fail_on=None):
    def make(tool, new_id):
        def run(args):
            if tool == fail_on:
                raise RuntimeError("backend said no")
            log.append((tool, args))
            return {"id": new_id}
        return run
    return {"create_order": make("create_order", "SO-9"), "create_invoice": make("create_invoice", "IV-4")}


def test_submit_approve_replays_in_order(gate):
    b = make_bridge()
    record(b)
    pkg = b.package("Order for Acme")
    d = submit(gate, pkg)
    assert d["ok"] and "PENDING-1" in d["preview"]
    log = []
    r = approve(gate, pkg, d["draft_id"], "yes do it", executors(log))
    assert r["ok"] and r["result"]["failed_at"] is None
    assert log == [("create_order", {"customer": "C-1", "qty": 5}),
                   ("create_invoice", {"order": "SO-9", "note": "for SO-9"})]
    assert approve(gate, pkg, d["draft_id"], "yes do it", executors([]))["error"] == "draft_already_used"


def test_tampered_package_is_refused(gate):
    b = make_bridge()
    record(b)
    pkg = b.package("x")
    d = submit(gate, pkg)
    pkg["calls"][0]["args"]["qty"] = 500
    log = []
    assert approve(gate, pkg, d["draft_id"], "yes", executors(log))["error"] == "draft_args_changed"
    assert log == []


def test_partial_failure_stops_and_reports(gate):
    b = make_bridge()
    record(b)
    pkg = b.package("x")
    d = submit(gate, pkg)
    log = []
    r = approve(gate, pkg, d["draft_id"], "yes", executors(log, fail_on="create_invoice"))
    assert r["ok"] and r["result"]["failed_at"] == "PENDING-2" and "backend said no" in r["result"]["error"]
    assert [c["placeholder"] for c in r["result"]["completed"]] == ["PENDING-1"]


def test_missing_executor_fails_the_draft(gate):
    b = make_bridge()
    record(b)
    pkg = b.package("x")
    d = submit(gate, pkg)
    r = approve(gate, pkg, d["draft_id"], "yes", {"create_order": lambda a: {"id": 1}})
    assert r["error"] == "action_failed" and "create_invoice" in r["message"]
