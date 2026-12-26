# SPDX-License-Identifier: MIT
"""The log is broken on purpose in every way the chain promises to find, and in the ways it says it cannot."""
import multiprocessing
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time

import pytest

from ownersword import chain
from ownersword.send_gate import SendGate

ARGS = {"to": "buyer@example.org", "body": "Quote"}
OLD_SCHEMA = """
CREATE TABLE outbound_drafts (draft_id INTEGER PRIMARY KEY AUTOINCREMENT, tool TEXT NOT NULL, caller TEXT NOT NULL DEFAULT '',
  args TEXT NOT NULL, args_hash TEXT NOT NULL, preview TEXT NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT 'draft',
  owner_confirm TEXT, created_at REAL NOT NULL, sent_at REAL);
CREATE TABLE audit (id INTEGER PRIMARY KEY AUTOINCREMENT, draft_id INTEGER, ts REAL NOT NULL, event TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '');
CREATE INDEX audit_draft ON audit (draft_id);
"""


def one(gate, action=lambda a: "done", **extra):
    d = gate.call("send_email", ARGS, str, action)
    return gate.call("send_email", dict(ARGS, draft_id=d["draft_id"], owner_confirm="yes", **extra), str, action)


def sql(path, *statements):
    db = sqlite3.connect(path)
    for s in statements:
        db.execute(s)
    db.commit()
    db.close()


@pytest.fixture
def path(tmp_path):
    """Three approvals, nine rows."""
    p = str(tmp_path / "gate.db")
    gate = SendGate(p, min_age_s=0)
    for _ in range(3):
        assert one(gate)["ok"]
    assert chain.verify(p) and chain.verify(p).rows == 9
    return p


# ---- rows broken on purpose --------------------------------------------------------------------------------

@pytest.mark.parametrize("statement,bad", [
    ("UPDATE audit SET detail = 'yes, all of them' WHERE id = 5", 5),
    ("UPDATE audit SET event = 'denied:too_fast' WHERE id = 5", 5),
    ("UPDATE audit SET ts = ts + 0.001 WHERE id = 5", 5),
    ("UPDATE audit SET draft_id = 1 WHERE id = 5", 5),
    ("UPDATE audit SET draft_id = NULL WHERE id = 1", 1),
    ("UPDATE audit SET detail = X'00ff' WHERE id = 5", 5),
    ("UPDATE audit SET hash = NULL WHERE id = 5", 5),
    ("UPDATE audit SET hash = '' WHERE id = 5", 5),
    ("UPDATE audit SET hash = X'00' WHERE id = 5", 5),
    ("UPDATE audit SET hash = 'before-chain:' || hash WHERE id = 5", 5),
    ("UPDATE audit SET hash = 'before-chain:' || hash WHERE id = 1", 1),
    ("DELETE FROM audit WHERE id = 5", 5),
    ("DELETE FROM audit WHERE id = 1", 1),
    ("DELETE FROM audit WHERE id = 9", 9),
    ("DELETE FROM audit WHERE id > 6", 7),
    ("DELETE FROM audit", 1),
])
def test_one_change_is_found_and_named(path, statement, bad):
    sql(path, statement)
    r = chain.verify(path)
    assert not r and r.code == "broken" and r.exit_code == 1 and r.bad_id == bad, r


def test_two_rows_swapped(path):
    sql(path, "UPDATE audit SET id = 100 WHERE id = 4", "UPDATE audit SET id = 4 WHERE id = 6",
        "UPDATE audit SET id = 6 WHERE id = 100")
    assert chain.verify(path).bad_id == 4


def test_a_row_added_in_the_middle(path):
    sql(path, "UPDATE audit SET id = -id WHERE id >= 5", "UPDATE audit SET id = 1 - id WHERE id < 0",
        "INSERT INTO audit (id, draft_id, ts, event, detail, hash) SELECT 5, draft_id, ts, event, detail, hash FROM audit WHERE id = 4")
    assert chain.verify(path).bad_id == 5


def test_a_row_added_at_the_end_without_the_log(path):
    sql(path, "INSERT INTO audit (draft_id, ts, event, detail) VALUES (1, 1, 'claimed', 'yes')")
    r = chain.verify(path)
    assert r.bad_id == 10 and "no hash" in r.reason


def test_writing_goes_on_after_damage_and_never_hides_it(path):
    sql(path, "DELETE FROM audit WHERE id > 6")
    assert one(SendGate(path, min_age_s=0))["ok"]             # a damaged log is reported, it does not stop the owner's work
    assert chain.verify(path).bad_id == 7
    sql(path, "UPDATE audit SET hash = NULL WHERE id = (SELECT max(id) FROM audit)")
    assert one(SendGate(path, min_age_s=0))["ok"]
    assert chain.verify(path).bad_id == 7


def test_everything_deleted_then_one_new_row(path):
    sql(path, "DELETE FROM audit", "DELETE FROM outbound_drafts")
    assert chain.verify(path).bad_id == 1
    assert one(SendGate(path, min_age_s=0))["ok"]
    r = chain.verify(path)
    assert r.exit_code == 1 and r.bad_id == 1 and "missing" in r.reason


def test_a_planted_highest_id_stops_nothing_from_being_told(path):
    gate, ran = SendGate(path, min_age_s=0), []
    d, late = (gate.call("send_email", ARGS, str, ran.append)["draft_id"] for _ in range(2))

    def plant(a):
        sql(path, "UPDATE sqlite_sequence SET seq = 9223372036854775807 WHERE name = 'audit'")
        return "done"
    r = gate.call("send_email", dict(ARGS, draft_id=late, owner_confirm="yes"), str, plant)
    assert r["ok"] and r["result"] == "done" and "OverflowError" in r["log_error"]
    assert gate.call("send_email", dict(ARGS, draft_id=d, owner_confirm="yes"), str, ran.append)["error"] == "log_failed"
    assert gate.call("send_email", dict(ARGS, draft_id=d), str, ran.append)["log_error"]
    assert gate.call("send_email", ARGS, str, ran.append)["error"] == "log_failed"
    assert ran == [] and gate.draft(d)["state"] == "draft" and chain.verify(path).code == "broken"


# ---- what only an anchor shows -----------------------------------------------------------------------------

def rewrite_all(path):
    """What somebody with full access can do: change a row and compute every hash again."""
    db = sqlite3.connect(path)
    db.execute("UPDATE audit SET detail = 'yes to everything' WHERE id = 5")
    db.execute("UPDATE outbound_drafts SET owner_confirm = 'yes to everything' WHERE draft_id = 2")
    before = ""
    for row in db.execute("SELECT id, draft_id, ts, event, detail FROM audit ORDER BY id").fetchall():
        before = chain.row_hash(before, row[0], dict(zip(("draft_id", "ts", "event", "detail"), row[1:])))
        db.execute("UPDATE audit SET hash = ? WHERE id = ?", (before, row[0]))
    db.commit()
    db.close()


def test_the_end_cut_off_with_the_counter(path):
    kept = chain.verify(path).last
    sql(path, "DELETE FROM audit WHERE id > 6", "UPDATE sqlite_sequence SET seq = 6 WHERE name = 'audit'",
        "DELETE FROM outbound_drafts WHERE draft_id = 3")
    assert chain.verify(path)                                 # the stated limit: the chain alone cannot see it
    r = chain.verify(path, [kept])
    assert r.exit_code == 1 and r.bad_id == 9 and "missing" in r.reason
    assert one(SendGate(path, min_age_s=0))["ok"]             # new rows take the place of the missing ones
    assert chain.verify(path, [kept]).bad_id == 9


def test_the_whole_table_rewritten(path):
    kept = chain.verify(path).last
    rewrite_all(path)
    assert chain.verify(path)                                 # the stated limit
    assert chain.verify(path, [kept]).bad_id == 9


def test_anchor_file(tmp_path):
    p, a = str(tmp_path / "g.db"), str(tmp_path / "anchors.txt")
    gate = SendGate(p, min_age_s=0, anchor=a)
    one(gate), one(gate)
    with open(a) as fh:
        text = fh.read()
    assert [i for i, _ in chain.read_anchors(text)] == [1, 2, 3, 4, 5, 6]
    r = gate.verify_log()
    assert r and r.not_anchored == 0
    with open(a, "a") as fh:                                  # a crash in the middle of a line
        fh.write("7 abc")
    one(gate)
    assert gate.verify_log().not_anchored == 0
    with open(a) as fh:
        assert [i for i, _ in chain.read_anchors(fh.read())] == [1, 2, 3, 4, 5, 6, 7, 8, 9]
    rewrite_all(p)
    assert gate.verify_log().bad_id == 5                      # every line counts, so the first changed row is named
    os.remove(a)
    assert gate.verify_log().code == "cannot_check"
    open(a, "w").close()
    assert gate.verify_log().code == "cannot_check"           # an emptied anchor is no proof


def test_rows_newer_than_the_anchor_are_counted(path):
    r = chain.verify(path, [(6, sqlite3.connect(path).execute("SELECT hash FROM audit WHERE id = 6").fetchone()[0])])
    assert r and r.not_anchored == 3


@pytest.mark.parametrize("anchor", ["/nowhere/at/all/anchors.txt", lambda i, h: 1 / 0])
def test_a_broken_anchor_does_not_stop_the_approval(tmp_path, caplog, anchor):
    p = str(tmp_path / "g.db")
    assert one(SendGate(p, min_age_s=0, anchor=anchor))["ok"]
    assert "not anchored" in caplog.text and chain.verify(p).rows == 3


def test_anchor_function(tmp_path):
    seen = []
    p = str(tmp_path / "g.db")
    one(SendGate(p, min_age_s=0, anchor=lambda i, h: seen.append((i, h))))
    assert [i for i, _ in seen] == [1, 2, 3] and chain.verify(p, seen)


# ---- the drafts: what was approved -------------------------------------------------------------------------

@pytest.mark.parametrize("statement", [
    "UPDATE outbound_drafts SET args = '{\"to\": \"x\"}' WHERE draft_id = 2",
    "UPDATE outbound_drafts SET preview = 'harmless' WHERE draft_id = 2",
    "UPDATE outbound_drafts SET tool = 'pay' WHERE draft_id = 2",
    "UPDATE outbound_drafts SET created_at = created_at - 1 WHERE draft_id = 2",
    "UPDATE outbound_drafts SET owner_confirm = 'yes, all' WHERE draft_id = 2",
    "UPDATE outbound_drafts SET owner_confirm = NULL WHERE draft_id = 2",
    "UPDATE outbound_drafts SET state = 'draft' WHERE draft_id = 2",
    "UPDATE outbound_drafts SET args_hash = 'x' WHERE draft_id = 2",
    "UPDATE outbound_drafts SET caller = 'x' WHERE draft_id = 2",
    "UPDATE outbound_drafts SET sent_at = sent_at - 1 WHERE draft_id = 2",
    "UPDATE outbound_drafts SET sent_at = NULL WHERE draft_id = 2",
    "UPDATE outbound_drafts SET state = 'failed' WHERE draft_id = 2",
    "INSERT INTO outbound_drafts (tool, args, args_hash, created_at, state) VALUES ('pay', '{}', '', 1, 'sent')",
])
def test_a_changed_draft_is_found(path, statement):
    sql(path, statement)
    r = chain.verify(path)
    assert r.exit_code == 1 and "draft" in r.reason, r


def test_a_used_draft_set_back_is_not_executed_again(path):
    gate, ran = SendGate(path, min_age_s=0), []
    sql(path, "UPDATE outbound_drafts SET state = 'draft', owner_confirm = NULL, sent_at = NULL WHERE draft_id = 2")
    r = gate.call("send_email", dict(ARGS, draft_id=2, owner_confirm="yes"), str, ran.append)
    assert r["error"] == "draft_already_used" and ran == []
    assert "says 'draft', the log says 'sent'" in chain.verify(path).reason


@pytest.mark.parametrize("change", [
    "args = replace(args, 'Quote', 'Other')", "preview = 'x'", "caller = 'x'", "created_at = created_at - 5"])
def test_a_draft_edited_before_the_approval_is_not_executed(path, change):
    gate, ran = SendGate(path, min_age_s=0), []
    d = gate.call("send_email", ARGS, str, ran.append)["draft_id"]
    sql(path, "UPDATE outbound_drafts SET %s WHERE draft_id = %d" % (change, d))
    r = gate.call("send_email", dict(ARGS, draft_id=d, owner_confirm="yes"), str, ran.append)
    assert r["error"] == "draft_not_as_logged" and ran == [] and chain.verify(path).code == "broken"


def test_a_draft_edited_while_it_is_confirmed_is_not_executed(tmp_path):
    p, ran = str(tmp_path / "g.db"), []

    def check(_words):                                        # after the arguments were compared
        sql(p, "UPDATE outbound_drafts SET args = '{}', args_hash = 'x'")
        return True
    assert one(SendGate(p, min_age_s=0, confirm_check=check), ran.append)["error"] == "draft_not_as_logged" and ran == []


def test_a_draft_edited_for_the_confirm_and_put_back_is_not_executed(tmp_path):
    """The caller confirms other arguments than the logged ones; the edit that made them pass is gone again at the claim."""
    from ownersword.send_gate import args_hash
    p, ran, other = str(tmp_path / "g.db"), [], dict(ARGS, to="other@example.org")
    d = SendGate(p, min_age_s=0).call("send_email", ARGS, str, ran.append)["draft_id"]
    sql(p, "UPDATE outbound_drafts SET args_hash = '%s'" % args_hash(other))

    def check(_words):
        sql(p, "UPDATE outbound_drafts SET args_hash = '%s'" % args_hash(ARGS))
        return True
    r = SendGate(p, min_age_s=0, confirm_check=check).call("send_email", dict(other, draft_id=d, owner_confirm="yes"), str, ran.append)
    assert r["error"] == "draft_not_as_logged" and ran == []


def test_a_draft_the_log_does_not_know_is_not_executed(path):
    from ownersword.send_gate import args_hash
    ran = []
    sql(path, "INSERT INTO outbound_drafts (tool, args, args_hash, created_at) VALUES "
              "('send_email', '{}', '%s', %f)" % (args_hash({}), time.time()))
    r = SendGate(path, min_age_s=0).call("send_email", {"draft_id": 4, "owner_confirm": "yes"}, str, ran.append)
    assert r["error"] == "draft_not_as_logged" and ran == []


def test_a_draft_id_given_out_twice_is_found(path):
    sql(path, "DELETE FROM outbound_drafts", "UPDATE sqlite_sequence SET seq = 0 WHERE name = 'outbound_drafts'")
    gate, ran = SendGate(path, min_age_s=0), []
    assert one(gate, ran.append)["error"] == "draft_already_used" and ran == []
    r = chain.verify(path)
    assert r.bad_id == 10 and "already 'sent'" in r.reason


def test_the_end_of_very_long_words_counts_too(tmp_path):
    p = str(tmp_path / "g.db")
    gate = SendGate(p, min_age_s=0)
    d = gate.call("send_email", ARGS, str, str)["draft_id"]
    assert gate.call("send_email", dict(ARGS, draft_id=d, owner_confirm="yes " * 900), str, str)["ok"] and chain.verify(p)
    sql(p, "UPDATE outbound_drafts SET owner_confirm = owner_confirm || 'x'")
    assert "words" in chain.verify(p).reason


def test_a_tool_or_caller_that_is_no_text(tmp_path):
    p = str(tmp_path / "g.db")
    gate = SendGate(p, min_age_s=0)
    d = gate.call(7, ARGS, str, str, caller=5)["draft_id"]
    assert gate.call(7, dict(ARGS, draft_id=d, owner_confirm="yes"), str, str)["ok"] and chain.verify(p)


def test_deleting_an_old_draft_is_allowed(path):
    sql(path, "DELETE FROM outbound_drafts WHERE draft_id = 1")
    assert chain.verify(path)


def test_failed_and_denied_and_long_words_verify(tmp_path):
    p = str(tmp_path / "g.db")
    gate = SendGate(p, min_age_s=0)
    assert one(gate, action=lambda a: 1 / 0)["error"] == "action_failed"
    d = gate.call("send_email", ARGS, str, str)
    assert gate.call("send_email", dict(ARGS, draft_id=d["draft_id"]), str, str)["error"] == "owner_confirm_missing"
    assert gate.call("send_email", dict(ARGS, draft_id=999), str, str)["error"] == "draft_not_found"
    words = "ส่งได้ \ud800 \x00 é " * 400                       # half a character must not be the reason nothing is recorded
    assert gate.call("send_email", dict(ARGS, draft_id=d["draft_id"], owner_confirm=words), str, str)["ok"]
    r = chain.verify(p)
    assert r and r.rows == 8, r


# ---- a log from before the chain ---------------------------------------------------------------------------

@pytest.fixture
def old(tmp_path):
    p = str(tmp_path / "old.db")
    db = sqlite3.connect(p)
    db.executescript(OLD_SCHEMA)
    for i in (1, 2):
        db.execute("INSERT INTO outbound_drafts (tool, args, args_hash, created_at) VALUES ('send_email', '{}', 'h', 1)")
        db.execute("INSERT INTO audit (draft_id, ts, event, detail) VALUES (?, 1, 'drafted', 'send_email')", (i,))
        db.execute("INSERT INTO audit (draft_id, ts, event, detail) VALUES (?, 2, 'denied:too_fast', 'x')", (i,))
    db.execute("DELETE FROM audit WHERE id = 2")              # a gap from before is no error
    db.commit()
    db.close()
    return p


def test_old_rows_move_over_and_are_never_called_proven(old, capsys):
    assert chain.verify(old).code == "cannot_check"           # not opened by the new version yet
    gate = SendGate(old, min_age_s=0)
    SendGate(old)                                             # a second start changes nothing
    one(gate)
    rows = gate.audit_log()
    assert [(r["id"], r["event"]) for r in rows[:3]] == [(1, "drafted"), (3, "drafted"), (4, "denied:too_fast")]
    assert [r["event"] for r in rows[3:6]] == ["kept_draft", "kept_draft", "chain_started"]
    assert [r["before_chain"] for r in rows] == [True] * 6 + [False] * 3
    r = chain.verify(old)
    assert r and (r.before_chain, r.rows) == (3, 3)
    assert chain.main(["verify", old]) == 0
    assert "3 older rows are from before the chain: NOT proven" in capsys.readouterr().out


@pytest.mark.parametrize("statement,bad", [
    ("UPDATE audit SET detail = 'y' WHERE id = 3", 3),
    ("DELETE FROM audit WHERE id = 3", 4),
    ("UPDATE audit SET id = 2 WHERE id = 3", 2),
    ("DELETE FROM audit WHERE id = 4", 5),
    ("INSERT INTO audit (id, draft_id, ts, event) VALUES (2, 1, 1, 'claimed')", 2),
])
def test_an_old_row_changed_after_the_move(old, statement, bad):
    one(SendGate(old, min_age_s=0))
    sql(old, statement)
    assert chain.verify(old).bad_id == bad


@pytest.mark.parametrize("statement", [
    "UPDATE outbound_drafts SET args = 'x' WHERE draft_id = 1",
    "UPDATE outbound_drafts SET owner_confirm = 'forged' WHERE draft_id = 1",
    "UPDATE outbound_drafts SET sent_at = 5 WHERE draft_id = 1",
    "UPDATE outbound_drafts SET state = 'sent' WHERE draft_id = 1",
    "INSERT INTO outbound_drafts (draft_id, tool, args, args_hash, created_at, state) VALUES (-1, 'pay', '{}', '', 1, 'sent')",
])
def test_an_old_draft_changed_or_forged_after_the_move(old, statement):
    SendGate(old)
    assert chain.verify(old)
    sql(old, statement)
    assert chain.verify(old).exit_code == 1


def test_an_old_draft_under_a_deleted_id(old):
    sql(old, "DELETE FROM outbound_drafts WHERE draft_id = 1")
    SendGate(old)
    sql(old, "INSERT INTO outbound_drafts (draft_id, tool, args, args_hash, created_at, state) VALUES (1, 'pay', '{}', '', 1, 'sent')")
    assert chain.verify(old).reason == "draft 1 is not in the log"


def test_an_old_draft_can_still_be_approved_once(old):
    from ownersword.send_gate import args_hash
    sql(old, "UPDATE outbound_drafts SET args_hash = '%s', created_at = %f" % (args_hash({}), time.time()))
    gate, ran = SendGate(old, min_age_s=0), []
    confirm = {"draft_id": 1, "owner_confirm": "yes"}
    assert gate.call("send_email", confirm, str, ran.append)["ok"] and chain.verify(old)
    sql(old, "UPDATE outbound_drafts SET state = 'draft' WHERE draft_id = 1")
    assert gate.call("send_email", confirm, str, ran.append)["error"] == "draft_already_used" and len(ran) == 1


def test_newest_old_rows_pruned_before_the_move(old):
    sql(old, "DELETE FROM audit WHERE id = 4")
    one(SendGate(old, min_age_s=0))
    r = chain.verify(old)
    assert r and (r.before_chain, r.rows) == (2, 3)
    sql(old, "DELETE FROM audit", "DELETE FROM outbound_drafts")
    one(SendGate(old, min_age_s=0))
    assert chain.verify(old).bad_id == 1


def test_the_old_version_writing_after_the_move_is_named(old):
    one(SendGate(old, min_age_s=0))
    sql(old, "INSERT INTO audit (draft_id, ts, event, detail) VALUES (2, 9, 'claimed', 'yes')")
    assert "no hash" in chain.verify(old).reason


def test_two_programs_move_the_same_log_at_once(old):
    """All of them find an old log and wait for the same lock; the first moves it, the others must notice."""
    failed = []
    lock = sqlite3.connect(old, isolation_level=None)
    lock.execute("BEGIN IMMEDIATE")

    def start():
        try:
            SendGate(old)
        except Exception as e:  # noqa: BLE001
            failed.append(e)
    threads = [threading.Thread(target=start) for _ in range(4)]
    [t.start() for t in threads]
    time.sleep(0.5)
    lock.execute("COMMIT")
    lock.close()
    [t.join() for t in threads]
    assert not failed and chain.verify(old).before_chain == 3


def test_a_move_that_fails_halfway_leaves_the_old_log(old, monkeypatch):
    real, calls = chain.row_hash, []

    def breaks(*a, **k):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("power cut")
        return real(*a, **k)
    monkeypatch.setattr(chain, "row_hash", breaks)
    with pytest.raises(RuntimeError):
        SendGate(old)
    monkeypatch.undo()
    assert "no chain yet" in chain.verify(old).reason
    SendGate(old)
    assert chain.verify(old).before_chain == 3


# ---- several writers, and a crash ---------------------------------------------------------------------------

def _writer(path, n):
    gate = SendGate(path, min_age_s=0)
    for _ in range(n):
        assert one(gate)["ok"]
        assert "log_error" not in gate.call("send_email", {"draft_id": 10 ** 6}, str, str)       # a refusal is a row too


def test_two_programs_write_at_once(tmp_path):
    p = str(tmp_path / "g.db")
    ctx = multiprocessing.get_context("spawn")
    procs = [ctx.Process(target=_writer, args=(p, 10)) for _ in range(3)]
    [x.start() for x in procs], [x.join(60) for x in procs]
    assert [x.exitcode for x in procs] == [0] * 3
    r = chain.verify(p)
    assert r and r.rows == 3 * 10 * 4


CRASH = """
import os, signal, sys
from ownersword import chain, send_gate
real, n = chain.append, [0]
def dies(db, *a):
    out = real(db, *a)
    n[0] += 1
    if n[0] == int(sys.argv[2]):
        os.kill(os.getpid(), signal.SIGKILL)      # after the row, before COMMIT
    return out
chain.append = dies
gate = send_gate.SendGate(sys.argv[1], min_age_s=0)
ran = lambda a: open(sys.argv[1] + ".ran", "a").write("x")
a = {"to": "x"}
d = gate.call("t", a, str, ran)
gate.call("t", dict(a, draft_id=d["draft_id"], owner_confirm="yes"), str, ran)
"""


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="no SIGKILL here")
@pytest.mark.parametrize("at,ran,rows,states", [
    (1, False, 0, []),                       # while drafting: nothing is there
    (2, False, 1, ["draft"]),                # while approving: not executed, the draft can be confirmed again
    (3, True, 2, ["sending"]),               # while recording the result: it did run, and can never run twice
])
def test_killed_in_the_middle_of_a_write(tmp_path, at, ran, rows, states):
    p = str(tmp_path / "g.db")
    src = os.path.dirname(os.path.dirname(os.path.abspath(chain.__file__)))
    x = subprocess.run([sys.executable, "-c", CRASH, p, str(at)], env=dict(os.environ, PYTHONPATH=src), timeout=60)
    assert x.returncode == -signal.SIGKILL
    assert os.path.exists(p + ".ran") == ran
    db = sqlite3.connect(p)
    assert [r[0] for r in db.execute("SELECT state FROM outbound_drafts")] == states
    db.close()
    r = chain.verify(p)
    assert (r.rows == rows and r) if rows else r.code == "cannot_check", r
    assert one(SendGate(p, min_age_s=0))["ok"] and chain.verify(p).rows == rows + 3


# ---- the log cannot be written ------------------------------------------------------------------------------

def no_log(path, event):
    sql(path, "CREATE TRIGGER no_log BEFORE INSERT ON audit WHEN NEW.event GLOB '%s' "
              "BEGIN SELECT RAISE(ABORT, 'disk full'); END" % event)


def test_no_log_no_action_and_the_approval_is_not_lost(path):
    gate, ran = SendGate(path, min_age_s=0), []
    d = gate.call("send_email", ARGS, str, ran.append)
    no_log(path, "claimed")
    confirm = dict(ARGS, draft_id=d["draft_id"], owner_confirm="yes")
    r = gate.call("send_email", confirm, str, ran.append)
    assert r["error"] == "log_failed" and "disk full" in r["message"] and ran == []
    assert gate.draft(d["draft_id"])["state"] == "draft" and gate.draft(d["draft_id"])["owner_confirm"] is None
    sql(path, "DROP TRIGGER no_log")
    assert gate.call("send_email", confirm, str, ran.append)["ok"] and len(ran) == 1
    assert chain.verify(path)


def test_no_log_a_refusal_stays_a_refusal(path):
    gate = SendGate(path, min_age_s=0)
    d = gate.call("send_email", ARGS, str, str)
    no_log(path, "denied:*")
    r = gate.call("send_email", dict(ARGS, draft_id=d["draft_id"]), str, str)
    assert r["error"] == "owner_confirm_missing" and "disk full" in r["log_error"]


@pytest.mark.parametrize("event,action,ok", [("sent", lambda a: "m1", True), ("failed", lambda a: 1 / 0, False)])
def test_no_log_after_the_action_tells_the_truth_and_never_repeats(path, event, action, ok):
    gate = SendGate(path, min_age_s=0)
    d = gate.call("send_email", ARGS, str, action)
    no_log(path, event)
    confirm = dict(ARGS, draft_id=d["draft_id"], owner_confirm="yes")
    r = gate.call("send_email", confirm, str, action)
    assert r["ok"] is ok and "disk full" in r["log_error"]
    assert gate.draft(d["draft_id"])["state"] == "sending"
    assert gate.call("send_email", confirm, str, action)["error"] == "draft_already_used"
    assert chain.verify(path)


def test_a_slow_confirm_check_does_not_hold_the_log(tmp_path):
    p = str(tmp_path / "g.db")
    other = SendGate(p, min_age_s=0)

    def check(_words):
        assert one(other)["ok"]                               # would wait for the lock and fail if the gate held it
        return True
    assert one(SendGate(p, min_age_s=0, confirm_check=check))["ok"] and chain.verify(p)


def test_refusals_at_the_same_moment_are_all_logged(tmp_path, monkeypatch):
    """Without the lock taken first, two writers read the same last row and one of them is thrown out."""
    p, real = str(tmp_path / "g.db"), chain._highest
    gate = SendGate(p)
    monkeypatch.setattr(chain, "_highest", lambda db: (time.sleep(0.05), real(db))[1])
    out = []
    threads = [threading.Thread(target=lambda: out.append(gate.call("t", {"draft_id": 7}, str, str))) for _ in range(6)]
    [t.start() for t in threads], [t.join() for t in threads]
    assert [r for r in out if "log_error" in r] == [] and chain.verify(p).rows == 6


def test_one_draft_confirmed_twice_at_the_same_moment(tmp_path):
    p, ran, second = str(tmp_path / "g.db"), [], []
    gate = SendGate(p, min_age_s=0)
    d = gate.call("send_email", ARGS, str, ran.append)
    confirm = dict(ARGS, draft_id=d["draft_id"], owner_confirm="yes")

    def check(_words):                                        # the other confirm comes in after this one passed the state check
        second.append(gate.call("send_email", confirm, str, ran.append))
        return True
    late = SendGate(p, min_age_s=0, confirm_check=check).call("send_email", confirm, str, ran.append)
    assert second[0]["ok"] and late["error"] == "draft_already_used" and len(ran) == 1 and chain.verify(p)


# ---- the command --------------------------------------------------------------------------------------------

def test_command(path, tmp_path, capsys, monkeypatch):
    def run(*a):
        return subprocess.run([sys.executable, "-m", "ownersword.chain", *a], capture_output=True, text=True, timeout=60,
                              env=dict(os.environ, PYTHONPATH=os.path.dirname(os.path.dirname(os.path.abspath(chain.__file__)))))
    out = run("last", path)
    assert out.returncode == 0
    anchor = tmp_path / "a.txt"
    anchor.write_text(out.stdout)
    assert "0 rows are newer" in run("verify", path, "--anchor", str(anchor)).stdout
    assert "no anchor given" in run("verify", path).stdout
    sql(path, "UPDATE audit SET detail = 'x' WHERE id = 5")
    bad = run("verify", path)
    assert bad.returncode == 1 and "row 5 " in bad.stderr and bad.stdout == ""
    assert run("last", path).returncode == 1                  # never anchor a broken log
    assert chain.main(["verify", str(tmp_path / "none.db")]) == 2 and not (tmp_path / "none.db").exists()
    assert chain.main(["verify", path, "--anchor", str(tmp_path / "none")]) == 2
    (tmp_path / "text.db").write_text("not a database at all, just text" * 40)
    assert chain.main(["verify", str(tmp_path / "text.db")]) == 2
    SendGate(str(tmp_path / "empty.db"))
    assert chain.main(["verify", str(tmp_path / "empty.db")]) == 2


def test_verify_changes_nothing(path, tmp_path):
    copy = str(tmp_path / "copy.db")
    shutil.copy(path, copy)
    chain.verify(path)
    with open(path, "rb") as a, open(copy, "rb") as b:
        assert a.read() == b.read()


def test_a_long_log_is_quick(tmp_path):
    p = str(tmp_path / "g.db")
    SendGate(p)
    db = sqlite3.connect(p, isolation_level=None)
    db.execute("BEGIN IMMEDIATE")
    for _ in range(20000):
        chain.append(db, None, 1.5, "denied:draft_not_found", "no draft 7")
    db.execute("COMMIT")
    db.close()
    t = time.monotonic()
    assert chain.verify(p).rows == 20000 and time.monotonic() - t < 20


# ---- the functions for your own database --------------------------------------------------------------------

def test_check_with_your_own_rows():
    rows, before = [], ""
    for i in range(1, 4):
        before = chain.row_hash(before, i, {"who": "me", "n": i})
        rows.append((i, {"who": "me", "n": i}, before))
    assert chain.check(rows).last == (3, before)
    assert chain.check(rows, [(3, before)], highest_id=3).not_anchored == 0
    assert chain.check(rows[:2], highest_id=3).bad_id == 3
    assert chain.check([rows[0], rows[2], rows[1]]).bad_id == 2
    assert chain.check([]).code == "cannot_check" and chain.check([], highest_id=2).bad_id == 1
    late = chain.row_hash(before, 4, {}, old=True)            # a new row passed off as one from before the chain
    assert chain.check([*rows, (4, {}, late)]).bad_id == 4
    assert chain.check([(2, {}, chain.row_hash("", 2, {}))]).bad_id == 1
    assert chain.row_hash("", 1, {}) != chain.row_hash("", 1, {}, old=True)
