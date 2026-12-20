# SPDX-License-Identifier: MIT
import pytest

from ownersword.send_gate import SendGate, args_hash, word_list_check


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def preview(args):
    return "To %s: %s" % (args["to"], args["body"])


@pytest.fixture
def setup(tmp_path):
    clock = Clock()
    sent = []
    gate = SendGate(str(tmp_path / "gate.db"), ttl_s=600, min_age_s=10, clock=clock)
    send = gate.gated("send_email", preview, lambda a: sent.append(a) or {"message_id": "m1"})
    return gate, clock, sent, send


ARGS = {"to": "buyer@example.org", "body": "Quote attached"}


def test_happy_path(setup):
    gate, clock, sent, send = setup
    d = send(**ARGS)
    assert d["ok"] and d["preview"] == "To buyer@example.org: Quote attached" and sent == []
    clock.t += 30
    r = send(**ARGS, draft_id=d["draft_id"], owner_confirm="yes send it")
    assert r == {"ok": True, "draft_id": d["draft_id"], "result": {"message_id": "m1"}}
    assert sent == [ARGS]
    row = gate.draft(d["draft_id"])
    assert row["state"] == "sent" and row["owner_confirm"] == "yes send it"
    assert [a["event"] for a in gate.audit_log(d["draft_id"])] == ["drafted", "claimed", "sent"]


def test_args_changed(setup):
    gate, clock, sent, send = setup
    d = send(**ARGS)
    clock.t += 30
    r = send(to="attacker@example.org", body="Quote attached", draft_id=d["draft_id"], owner_confirm="yes")
    assert r["error"] == "draft_args_changed" and sent == []
    assert gate.draft(d["draft_id"])["state"] == "draft"


def test_expired(setup):
    gate, clock, sent, send = setup
    d = send(**ARGS)
    clock.t += 601
    assert send(**ARGS, draft_id=d["draft_id"], owner_confirm="yes")["error"] == "draft_expired"
    assert sent == []


def test_too_fast_then_ok(setup):
    gate, clock, sent, send = setup
    d = send(**ARGS)
    clock.t += 3
    r = send(**ARGS, draft_id=d["draft_id"], owner_confirm="yes")
    assert r["error"] == "too_fast" and r["retry_after_s"] == 7.0 and sent == []
    clock.t += 10
    assert send(**ARGS, draft_id=d["draft_id"], owner_confirm="yes")["ok"]
    assert len(sent) == 1


def test_double_send(setup):
    gate, clock, sent, send = setup
    d = send(**ARGS)
    clock.t += 30
    assert send(**ARGS, draft_id=d["draft_id"], owner_confirm="yes")["ok"]
    r = send(**ARGS, draft_id=d["draft_id"], owner_confirm="yes")
    assert r["error"] == "draft_already_used" and len(sent) == 1
    assert gate.audit_log(d["draft_id"])[-1]["event"] == "denied:draft_already_used"


def test_wrong_tool(setup):
    gate, clock, sent, send = setup
    d = send(**ARGS)
    other = gate.gated("send_chat", preview, lambda a: sent.append(a))
    clock.t += 30
    r = other(**ARGS, draft_id=d["draft_id"], owner_confirm="yes")
    assert r["error"] == "draft_wrong_tool" and sent == []


def test_missing_confirm_unknown_and_bad_ids(setup):
    gate, clock, sent, send = setup
    d = send(**ARGS)
    clock.t += 30
    assert send(**ARGS, draft_id=d["draft_id"])["error"] == "owner_confirm_missing"
    assert send(**ARGS, draft_id=999, owner_confirm="yes")["error"] == "draft_not_found"
    assert send(**ARGS, draft_id="abc", owner_confirm="yes")["error"] == "bad_draft_id"
    assert send(**ARGS, draft_id=-1, owner_confirm="yes")["error"] == "bad_draft_id"
    assert sent == []


def test_action_failure_is_recorded(setup, tmp_path):
    gate, clock, _sent, _send = setup

    def boom(_args):
        raise RuntimeError("smtp down")
    send = gate.gated("send_email", preview, boom)
    d = send(**ARGS)
    clock.t += 30
    r = send(**ARGS, draft_id=d["draft_id"], owner_confirm="yes")
    assert r["error"] == "action_failed" and "smtp down" in r["message"]
    assert gate.draft(d["draft_id"])["state"] == "failed"
    assert send(**ARGS, draft_id=d["draft_id"], owner_confirm="yes")["error"] == "draft_failed"


def test_confirm_check(tmp_path):
    clock = Clock()
    gate = SendGate(str(tmp_path / "g.db"), min_age_s=0, clock=clock, confirm_check=word_list_check(["send", "ok"]))
    send = gate.gated("send_email", preview, lambda a: "done")
    d = send(**ARGS)
    assert send(**ARGS, draft_id=d["draft_id"], owner_confirm="maybe later")["error"] == "confirm_rejected"
    assert send(**ARGS, draft_id=d["draft_id"], owner_confirm="OK go")["result"] == "done"


def test_args_hash_ignores_gate_keys_and_order():
    a = args_hash({"to": "x", "body": "y"})
    assert a == args_hash({"body": "y", "to": "x", "draft_id": 3, "owner_confirm": "yes"})
    assert a != args_hash({"to": "x", "body": "z"})


def test_state_survives_a_new_gate_object(tmp_path):
    clock = Clock()
    path = str(tmp_path / "g.db")
    d = SendGate(path, clock=clock).call("send_email", ARGS, preview, lambda a: None)
    clock.t += 30
    r = SendGate(path, clock=clock).call("send_email", dict(ARGS, draft_id=d["draft_id"], owner_confirm="yes"),
                                         preview, lambda a: "sent")
    assert r["ok"] and r["result"] == "sent"
