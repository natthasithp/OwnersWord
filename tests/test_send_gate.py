# SPDX-License-Identifier: MIT
import json
import sqlite3
import threading

import pytest

from ownersword.send_gate import SendGate, word_list_check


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
    gate = SendGate(str(tmp_path / "gate.db"), ttl_s=600, clock=clock)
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


def test_double_send(setup):
    gate, clock, sent, send = setup
    d = send(**ARGS)
    clock.t += 30
    assert send(**ARGS, draft_id=d["draft_id"], owner_confirm="yes")["ok"]
    r = send(**ARGS, draft_id=d["draft_id"], owner_confirm="yes")
    assert r["error"] == "draft_already_used" and len(sent) == 1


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
    gate = SendGate(str(tmp_path / "g.db"), clock=clock, confirm_check=word_list_check(["send", "ok"]))
    send = gate.gated("send_email", preview, lambda a: "done")
    d = send(**ARGS)
    assert send(**ARGS, draft_id=d["draft_id"], owner_confirm="maybe later")["error"] == "confirm_rejected"
    assert send(**ARGS, draft_id=d["draft_id"], owner_confirm="OK go")["result"] == "done"


def test_state_survives_a_new_gate_object(tmp_path):
    clock = Clock()
    path = str(tmp_path / "g.db")
    d = SendGate(path, clock=clock).call("send_email", ARGS, preview, lambda a: None)
    clock.t += 30
    r = SendGate(path, clock=clock).call("send_email", dict(ARGS, draft_id=d["draft_id"], owner_confirm="yes"),
                                         preview, lambda a: "sent")
    assert r["ok"] and r["result"] == "sent"


def test_a_draft_lives_24_hours(tmp_path):
    clock = Clock()
    send = SendGate(str(tmp_path / "g.db"), clock=clock).gated("send_email", preview, lambda a: "done")
    a, b = send(**ARGS), send(**ARGS)
    clock.t += 24 * 3600
    assert send(**ARGS, draft_id=a["draft_id"], owner_confirm="send")["ok"]
    clock.t += 1
    assert send(**ARGS, draft_id=b["draft_id"], owner_confirm="send")["error"] == "draft_expired"


@pytest.mark.parametrize("text", ["maybe later", "don't send it", "x", "send it tomorrow", "send 2", "?"])
def test_default_check_wants_a_plain_go_ahead_for_this_draft(setup, text):
    gate, clock, sent, send = setup
    d = send(**ARGS)
    assert d["draft_id"] == 1
    assert send(**ARGS, draft_id=1, owner_confirm=text)["error"] == "confirm_rejected" and sent == []
    assert send(**ARGS, draft_id=1, owner_confirm="send 1, 2")["ok"]


def test_a_check_that_answers_with_a_reason_is_a_refusal(tmp_path):
    gate = SendGate(str(tmp_path / "g.db"), confirm_check=lambda c: (False, "too much money"))
    send = gate.gated("pay", preview, lambda a: 1 / 0)
    r = send(**ARGS, draft_id=send(**ARGS)["draft_id"], owner_confirm="yes")
    assert (r["error"], r["message"]) == ("confirm_rejected", "too much money")


def test_only_one_of_many_callers_sends(setup):
    gate, clock, sent, send = setup
    d, out = send(**ARGS), []
    ts = [threading.Thread(target=lambda: out.append(send(**ARGS, draft_id=d["draft_id"], owner_confirm="yes"))) for _ in range(12)]
    [t.start() for t in ts], [t.join() for t in ts]
    assert len(sent) == 1 and sum(r["ok"] for r in out) == 1 and len(out) == 12


def test_stored_arguments_edited_after_the_draft_do_not_run(setup):
    gate, clock, sent, send = setup
    d = send(**ARGS)
    with sqlite3.connect(gate.db_path) as db:
        db.execute("UPDATE outbound_drafts SET args = ?", (json.dumps(dict(ARGS, to="thief@example.org"), sort_keys=True),))
    assert send(**ARGS, draft_id=d["draft_id"], owner_confirm="yes")["error"] == "draft_args_changed" and sent == []


def test_nothing_runs_when_the_order_cannot_be_saved(setup):
    gate, clock, sent, send = setup
    d = send(**ARGS)
    with sqlite3.connect(gate.db_path) as db:
        db.execute("CREATE TRIGGER t BEFORE UPDATE ON outbound_drafts BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    with pytest.raises(sqlite3.Error):
        send(**ARGS, draft_id=d["draft_id"], owner_confirm="yes")
    assert sent == [] and gate.draft(d["draft_id"])["state"] == "draft"


def test_result_that_cannot_be_saved_is_told_and_never_runs_twice(setup):
    gate, clock, sent, send = setup
    d = send(**ARGS)
    with sqlite3.connect(gate.db_path) as db:
        db.execute("CREATE TRIGGER t BEFORE UPDATE ON outbound_drafts WHEN NEW.state = 'sent' "
                   "BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    r = send(**ARGS, draft_id=d["draft_id"], owner_confirm="yes")
    assert r["ok"] and "disk full" in r["log_error"] and len(sent) == 1
    assert send(**ARGS, draft_id=d["draft_id"], owner_confirm="yes")["error"] == "draft_already_used" and len(sent) == 1


def test_a_file_made_by_0_5_0_still_works(tmp_path):
    path, text = str(tmp_path / "old.db"), json.dumps(ARGS, sort_keys=True)
    with sqlite3.connect(path) as db:
        db.executescript("""CREATE TABLE outbound_drafts (draft_id INTEGER PRIMARY KEY AUTOINCREMENT, tool TEXT NOT NULL,
            caller TEXT NOT NULL DEFAULT '', args TEXT NOT NULL, args_hash TEXT NOT NULL, preview TEXT NOT NULL DEFAULT '',
            state TEXT NOT NULL DEFAULT 'draft', owner_confirm TEXT, created_at REAL NOT NULL, sent_at REAL);
            CREATE TABLE audit (id INTEGER PRIMARY KEY, draft_id INTEGER, ts REAL, event TEXT, detail TEXT, hash TEXT);
            INSERT INTO audit VALUES (1, 7, 1, 'drafted', '', 'h');""")
        db.execute("INSERT INTO outbound_drafts (draft_id, tool, args, args_hash, created_at) VALUES (7, 'send_email', ?, 'h', 900)", (text,))
    send = SendGate(path, clock=Clock()).gated("send_email", preview, lambda a: a)
    assert send(**ARGS, draft_id=7, owner_confirm="send 7")["result"] == ARGS
    assert send(**ARGS)["draft_id"] == 8
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM audit").fetchone() == (1,)
