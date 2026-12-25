# SPDX-License-Identifier: MIT
"""ownersword.trust: what opens a kind, what closes it, and that every doubt answers "ask". All kinds are invented."""
import json
import os
import sqlite3
import subprocess
import sys
import threading

import pytest

from ownersword.trust import MemoryStore, Rule, SqliteStore, Trust, TrustError, check_store

DAY = 86400


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture(params=["memory", "sqlite"])
def store(request, tmp_path):
    return MemoryStore() if request.param == "memory" else SqliteStore(tmp_path / "trust.db")


def make(store, clock=None, n=3, never=("*pay*",), **rule):
    return Trust(store, {"tag_photo": Rule(clean_in_a_row=n, **rule)}, never=never, clock=clock or Clock())


def clean(t, count, kind="tag_photo", start=0, step=3600):
    for i in range(start, start + count):
        t.clock.t += step
        t.record(kind, "ref-%d" % i, "clean", "yes")
    t.clock.t += step


def code(t, ref="new", kind="tag_photo"):
    a = t.decide(kind, ref)
    assert bool(a) is a.alone is (a.code == "earned")
    assert a.reason
    return a.code


# ---- opening and closing -------------------------------------------------------------------------------------

def test_the_default_opens_nothing(store):
    t = Trust(store)
    assert code(t) == "unknown_kind"
    with pytest.raises(TrustError):
        t.record("tag_photo", "a", "clean", "yes")


def test_n_minus_one_n_and_n_plus_one(store):
    t = make(store)
    clean(t, 2)
    assert code(t, "x") == "not_yet"
    clean(t, 1, start=2)
    assert code(t, "x") == "earned"
    clean(t, 1, start=3)
    assert code(t, "y") == "earned"


@pytest.mark.parametrize("bad", ["edited", "rejected"])
def test_one_correction_closes_and_the_count_starts_again(store, bad):
    t = make(store)
    clean(t, 3)
    assert code(t, "x") == "earned"
    t.record("tag_photo", "x", bad)                       # the item that went alone turned out wrong
    assert code(t, "y") == "not_yet"
    clean(t, 2, start=10)
    assert code(t, "y") == "not_yet"
    clean(t, 1, start=12)
    assert code(t, "y") == "earned"


def test_a_reject_as_the_nth_decision_does_not_open(store):
    t = make(store)
    clean(t, 2)
    t.record("tag_photo", "third", "rejected")
    assert code(t) == "not_yet" and t.status("tag_photo")["streak"] == 0


def test_never_wins_over_a_thousand_clean_decisions():
    t = Trust(MemoryStore(), {"pay_rent": Rule(clean_in_a_row=1)}, never=["*pay*"], clock=Clock())
    for i in range(1000):                                 # written straight to the log: record() re-reads all of it each time
        t.clock.t += 3600
        t.store.append(lambda rows, head: t._seal(rows, "clean", "pay_rent", "ref-%d" % i, "yes", t.clock.t))
    assert t.status("pay_rent")["streak"] == len(t.history()) == 1000
    assert code(t, kind="pay_rent") == "never"
    assert code(t, kind=" PAY_rent ") == "never" and code(t, kind="pay\u200b_rent") == "never"


def test_revoke_is_immediate_and_stays_until_resume(store):
    t = make(store)
    clean(t, 3)
    t.revoke("tag_photo", "holiday")
    assert code(t) == "revoked"
    clean(t, 5, start=10)
    assert code(t) == "revoked"
    with pytest.raises(TrustError):
        t.resume("tag_photo", "not yet")
    t.resume("tag_photo", "yes")
    assert code(t) == "not_yet"                           # from zero
    clean(t, 3, start=20)
    assert code(t) == "earned"


def test_revoke_all_and_resume_all(store):
    t = Trust(store, {"a": Rule(1), "b": Rule(1)}, never=(), clock=Clock())
    clean(t, 1, "a")
    clean(t, 1, "b")
    t.revoke("a")
    t.revoke()
    t.resume(owner_words="ok")
    clean(t, 1, "a", start=5)
    clean(t, 1, "b", start=5)
    assert code(t, kind="a") == "revoked" and code(t, kind="b") == "earned"


def test_a_share_still_goes_to_the_person(store):
    t = make(store, sample_every=4)
    clean(t, 3)
    assert [code(t, "s%d" % i) for i in range(6)] == ["earned"] * 3 + ["sample"] * 3   # asks until the person decides one
    t.record("tag_photo", "s3", "clean", "yes")
    assert code(t, "s9") == "earned"


def test_trust_lapses(store):
    t = make(store, max_age_days=10)
    clean(t, 3)
    t.clock.t += 10 * DAY
    assert code(t) == "expired"
    clean(t, 1, start=10)
    assert code(t) == "not_yet"                           # starts at zero, it does not pick up the old count


def test_kinds_do_not_help_each_other(store):
    t = Trust(store, {"a": Rule(2), "b": Rule(2)}, never=(), clock=Clock())
    clean(t, 5, "a")
    assert code(t, kind="b") == "not_yet"
    t.record("b", "x", "rejected")
    assert code(t, kind="a") == "earned"


# ---- counting tricks -----------------------------------------------------------------------------------------

def test_one_reference_counts_once(store):
    t = make(store)
    for ref in ("a", "a", "A ", "a\u200b"):
        t.clock.t += 3600
        t.record("tag_photo", ref, "clean", "yes")
    assert t.status("tag_photo")["streak"] == 1


def test_a_reference_seen_before_a_closing_does_not_count_again(store):
    t = make(store)
    clean(t, 3)
    t.record("tag_photo", "bad", "rejected")
    clean(t, 3)                                           # the same three again
    t.record("tag_photo", "bad", "clean", "yes")
    assert t.status("tag_photo")["streak"] == 0


def test_the_same_item_never_goes_alone_twice(store):
    t = make(store)
    clean(t, 3)
    assert code(t, "x") == "earned" and code(t, "x") == "already_seen" and code(t, "ref-0") == "already_seen"


def test_ten_clicks_in_one_moment_are_one_decision(store):
    t = make(store, same_moment_s=20)
    clean(t, 10, step=5)
    assert t.status("tag_photo")["streak"] == 1


def test_a_renamed_kind_starts_at_zero_and_was_keeps_its_past(store):
    t = make(store)
    clean(t, 3)
    t.record("tag_photo", "bad", "rejected")
    renamed = Trust(store, {"label_photo": Rule(clean_in_a_row=1)}, never=(), clock=t.clock)
    assert code(renamed, kind="label_photo") == "not_yet"
    kept = Trust(store, {"label_photo": Rule(clean_in_a_row=1, was=("tag_photo",))}, never=(), clock=t.clock)
    t.clock.t += 60
    kept.record("label_photo", "ref-0", "clean", "yes")   # used under the old name
    assert code(kept, kind="label_photo") == "not_yet"
    assert kept.history("label_photo") == kept.history("tag_photo") != []
    blocked = Trust(store, {"label_photo": Rule(1, was=("tag_photo",))}, never=["tag_*"], clock=t.clock)
    assert code(blocked, kind="label_photo") == "never"


def test_only_a_go_ahead_counts_as_clean(store):
    t = make(store)
    for words in ("", "no", "don't send it yet", "yes but change the date", "did you send it?"):
        with pytest.raises(TrustError):
            t.record("tag_photo", "a", "clean", words)
    assert t.history() == []


@pytest.mark.parametrize("answer", [False, None, "no", 1, (False, "why"), (), ("yes",)])
def test_a_confirm_check_must_say_true(answer):
    t = Trust(MemoryStore(), {"a": Rule(1)}, never=(), confirm_check=lambda w: answer)
    with pytest.raises(TrustError):
        t.record("a", "x", "clean", "yes")


def test_a_crashing_confirm_check_records_nothing():
    t = Trust(MemoryStore(), {"a": Rule(1)}, never=(), confirm_check=lambda w: 1 / 0)
    with pytest.raises(TrustError):
        t.record("a", "x", "clean", "yes")
    t.record("a", "x", "rejected")                        # closing never needs words


def test_a_rejection_under_a_wrong_name_is_an_error(store):
    with pytest.raises(TrustError):
        make(store).record("tag_foto", "a", "rejected")


# ---- doubt means ask -----------------------------------------------------------------------------------------

def test_clock_moved_back(store):
    t = make(store)
    clean(t, 3)
    t.clock.t -= DAY
    assert code(t) == "clock_moved_back"
    t.record("tag_photo", "late", "clean", "yes")         # the log now holds a jump back: nothing before it is trusted
    t.clock.t += 60
    assert t.status("tag_photo")["streak"] == 1 and code(t) == "not_yet"


@pytest.mark.parametrize("now", [None, "noon", float("nan"), float("inf"), True])
def test_a_clock_without_time(now):
    t = make(MemoryStore())
    clean(t, 3)
    t.clock = lambda: now
    assert code(t) == "cannot_tell"


@pytest.mark.parametrize("ref", [None, 7, "", "  ", b"x", ["a"]])
def test_a_reference_that_is_no_text(store, ref):
    t = make(store)
    clean(t, 3)
    assert code(t, ref) in ("cannot_tell",)


def _sql(t, *lines):
    db = sqlite3.connect(t.store.path)
    with db:
        for ln in lines:
            db.execute(ln)
    db.close()


@pytest.mark.parametrize("damage", [
    "DELETE FROM trust_log WHERE n = 2",
    "DELETE FROM trust_log WHERE n = 4",
    "DELETE FROM trust_log WHERE n = 1",
    "DELETE FROM trust_log",
    "DELETE FROM trust_head",
    "UPDATE trust_head SET n = 3",
    "UPDATE trust_log SET body = replace(body, 'rejected', 'clean') WHERE n = 4",
    "UPDATE trust_log SET body = 'x' WHERE n = 3",
    "UPDATE trust_log SET body = x'00ff' WHERE n = 3",
    "UPDATE trust_log SET mark = '' WHERE n = 3",
    "UPDATE trust_log SET mark = 'é' WHERE n = 3",
    "UPDATE trust_log SET n = n + 100 WHERE n = 1",
    "INSERT INTO trust_log SELECT n + 100, body, mark FROM trust_log WHERE n = 1",
])
def test_a_damaged_record_asks_and_takes_nothing_more(tmp_path, damage):
    t = make(SqliteStore(tmp_path / "t.db"))
    clean(t, 3)
    t.record("tag_photo", "x", "rejected")
    clean(t, 3, start=10)
    assert code(t) == "earned"
    _sql(t, damage)
    assert code(t, "other") == "record_damaged" and t.status("tag_photo")["open"] is False
    with pytest.raises(TrustError):
        t.record("tag_photo", "y", "rejected")
    with pytest.raises(TrustError):
        t.history()


@pytest.mark.parametrize("damage", ["DROP TABLE trust_log", "DROP TABLE trust_head", "ALTER TABLE trust_log RENAME COLUMN body TO b"])
def test_a_store_that_is_down(tmp_path, damage):
    t = make(SqliteStore(tmp_path / "t.db"))
    clean(t, 3)
    _sql(t, damage)
    assert code(t) == "cannot_tell"


def test_a_file_that_is_gone_locked_or_rubbish(tmp_path):
    t = make(SqliteStore(tmp_path / "t.db", timeout_s=0.05))
    clean(t, 3)
    db = sqlite3.connect(t.store.path, isolation_level=None)
    db.execute("BEGIN EXCLUSIVE")
    assert code(t) == "cannot_tell"
    with pytest.raises(TrustError):
        t.record("tag_photo", "x", "rejected")            # the caller must hear that this was not kept
    db.execute("ROLLBACK")
    db.close()
    assert code(t) == "earned"
    with open(t.store.path, "wb") as fh:
        fh.write(b"rubbish" * 1000)
    assert code(t) == "cannot_tell"
    os.remove(t.store.path)
    assert code(t) == "cannot_tell"


def test_an_answer_that_cannot_be_written_down_is_ask():
    class ReadOnly(MemoryStore):
        def append(self, build):
            build(self.rows, self.head)
            raise OSError("disk full")
    good = make(MemoryStore())
    clean(good, 3)
    bad = ReadOnly()
    bad.rows, bad.head = good.store.rows, good.store.head
    assert code(make(bad, good.clock)) == "cannot_tell"


@pytest.mark.parametrize("event", [{"what": "opened"}, {"ts": "1"}, {"ts": None}, {"kind": 7}, {"note": None}])
def test_an_entry_from_another_version_asks(event):
    t = make(MemoryStore())
    clean(t, 3)
    body = json.dumps({"ts": 1.0, "what": "clean", "kind": "tag_photo", "ref": "z", "note": "", **event})
    t.store.append(lambda rows, head: (body, t._hash(rows[-1][1], body)))
    assert code(t) == "record_damaged"


def test_a_key_makes_a_rewritten_log_visible(tmp_path):
    s = SqliteStore(tmp_path / "t.db")
    rule = {"a": Rule(1)}
    forged = Trust(s, rule, never=(), clock=Clock())      # someone without the key writes a perfect log
    clean(forged, 1, "a")
    assert code(forged, kind="a") == "earned"
    assert code(Trust(s, rule, never=(), key=b"secret", clock=forged.clock), kind="a") == "record_damaged"


# ---- two at the same moment ----------------------------------------------------------------------------------

def test_many_threads_get_no_more_than_the_share(tmp_path):
    t = make(SqliteStore(tmp_path / "t.db"), sample_every=5)
    clean(t, 3)
    got = []
    threads = [threading.Thread(target=lambda i=i: got.append(code(t, "p%d" % i))) for i in range(16)]
    [x.start() for x in threads]
    [x.join() for x in threads]
    assert sorted(got) == ["earned"] * 4 + ["sample"] * 12


def test_the_same_item_from_two_processes_goes_once(tmp_path):
    path = str(tmp_path / "t.db")
    t = make(SqliteStore(path))
    clean(t, 3)
    src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
    prog = ("from ownersword.trust import *; print(Trust(SqliteStore(%r), {'tag_photo': Rule(3)}, never=(), "
            "clock=lambda: %r).decide('tag_photo', 'one').code)" % (path, t.clock.t))
    env = dict(os.environ, PYTHONPATH=src)
    runs = [subprocess.Popen([sys.executable, "-c", prog], stdout=subprocess.PIPE, text=True, env=env) for _ in range(4)]
    assert sorted(r.communicate()[0].strip() for r in runs) == ["already_seen"] * 3 + ["earned"]


# ---- the record, settings, helper ----------------------------------------------------------------------------

def test_the_log_says_why_it_went_alone(store):
    t = make(store)
    clean(t, 3)
    t.decide("tag_photo", "x")
    last = t.history("tag_photo")[-1]
    assert last["what"] == "alone" and last["ref"] == "x" and last["note"].startswith("3 clean decisions in a row (3 needed)")
    assert json.loads(json.dumps(t.history())) == t.history()


def test_asking_and_status_write_nothing(store):
    t = make(store)
    clean(t, 2)
    before = t.history()
    t.decide("tag_photo", "x")
    st = t.status("tag_photo")
    assert t.history() == before
    assert (st["open"], st["streak"], st["needed"]) == (False, 2, 3)


def test_settings_that_make_no_sense_are_refused():
    for kw in ({"clean_in_a_row": 0}, {"clean_in_a_row": True}, {"clean_in_a_row": "3"}, {"clean_in_a_row": 3, "sample_every": 1},
               {"clean_in_a_row": 3, "sample_every": 0}, {"clean_in_a_row": 3, "max_age_days": 0},
               {"clean_in_a_row": 3, "max_age_days": float("inf")}, {"clean_in_a_row": 3, "same_moment_s": -1},
               {"clean_in_a_row": 3, "was": "old"}):
        with pytest.raises(ValueError):
            Rule(**kw)
    with pytest.raises(TypeError):
        Rule()
    for kinds, never in (({"a": Rule(1)}, None), ({"a": Rule(1)}, "pay"), ({"a": 3}, ()), ({"*": Rule(1)}, ()),
                         ({"a": Rule(1), "A ": Rule(1)}, ()), ({"a": Rule(1), "b": Rule(1, was=("a",))}, ()), ({"": Rule(1)}, ())):
        with pytest.raises(ValueError):
            Trust(MemoryStore(), kinds, never)
    with pytest.raises(ValueError):
        SqliteStore(":memory:")


def test_check_store_passes_ours_and_catches_bad_ones(tmp_path):
    check_store(MemoryStore)
    check_store(lambda: SqliteStore(tmp_path / "c.db"))

    class NoLock(MemoryStore):
        def append(self, build):
            row = build(list(self.rows), self.head)
            if row is not None:
                self.rows.append(row)
                self.head = (len(self.rows), row[1])

    class NoHead(MemoryStore):
        def read(self):
            return list(self.rows), None

    class Swallows(MemoryStore):
        def append(self, build):
            try:
                super().append(build)
            except RuntimeError:
                pass

    class Refuses(MemoryStore):
        busy = threading.Lock()

        def append(self, build):
            if not self.busy.acquire(blocking=False):
                raise OSError("busy")
            with self.busy_done():
                super().append(build)

        def busy_done(self):
            import contextlib
            return contextlib.closing(type("Done", (), {"close": lambda _: self.busy.release()})())
    for bad, why in ((NoLock, "exclusive lock"), (NoHead, "head"), (Swallows, "come through"), (Refuses, "append failed")):
        with pytest.raises(AssertionError, match=why):
            check_store(bad)


def test_the_name_for_everything_is_not_an_earlier_name():
    with pytest.raises(ValueError):
        Trust(MemoryStore(), kinds={"a": Rule(1, was=("*",))}, never=["pay"])
    with pytest.raises(ValueError):
        Trust(MemoryStore(), kinds={"*": Rule(1)}, never=["pay"])


def test_going_back_to_an_old_name_with_was_keeps_the_correction():
    now, store = [1e9], MemoryStore()

    def trust(name, *was):
        return Trust(store, kinds={name: Rule(1, was=was)}, never=["pay"], clock=lambda: now[0])
    trust("old").record("old", "1", "clean", "yes")
    now[0] += 100
    trust("new", "old").record("new", "2", "rejected")
    assert not trust("old", "new").decide("old", "3")


def test_after_a_clock_that_jumped_ahead_trust_starts_from_zero():
    now = [1e9]
    t = Trust(MemoryStore(), kinds={"a": Rule(2)}, never=["pay"], clock=lambda: now[0])
    for ref in "12":
        now[0] += 100
        t.record("a", ref, "clean", "yes")
    now[0] += 1e7
    t.record("a", "3", "clean", "yes")
    now[0] -= 1e7 - 100
    assert t.decide("a", "x").code == "clock_moved_back"
    t.record("a", "4", "clean", "yes")
    assert t.decide("a", "x").code == "not_yet"
    now[0] += 100
    t.resume(owner_words="yes")
    assert t.decide("a", "x").code == "not_yet"


def test_only_a_resume_for_everything_undoes_a_revoke_for_everything():
    now = [1e9]
    t = Trust(MemoryStore(), kinds={"a": Rule(1)}, never=["pay"], clock=lambda: now[0])
    t.revoke()
    t.resume("a", "yes")
    assert t.decide("a", "x").code == "revoked"
    t.resume(owner_words="yes")
    assert t.decide("a", "x").code == "not_yet"
