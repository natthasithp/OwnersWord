# SPDX-License-Identifier: MIT
"""trust.py - let one kind of action go without asking, only after the person passed it N times in a row.

Failure it prevents: an approval gate that asks about everything trains the person to click yes without reading, and
the usual cure (an "always allow" switch) never closes again. Here a kind of action earns the right to go alone, and
loses it at the first correction:

  * N clean decisions in a row open a kind; one edited or rejected item closes it, and the count starts again at zero
  * a fixed share still goes to the person: after `sample_every - 1` went alone, the next one asks until they decide one
  * kinds on the never list never open, whatever the count
  * a kind the person has not looked at for `max_age_days` lapses
  * revoke() closes at once and stays closed until resume()
  * every doubt answers "ask": unknown kind, unreadable or damaged record, clock moved back, storage down

Nothing is stored as "open". The answer is worked out from the log of decisions each time, so there is no switch that can
be left on by mistake. An action goes alone only after that fact was written to the log.

    trust = Trust(SqliteStore("trust.db"), kinds={"tag_photo": Rule(clean_in_a_row=8)}, never=["*pay*", "*delete*"])
    if trust.decide("tag_photo", "photo-17"):      # an Answer: true only when it may go alone
        tag(photo)
    else:
        ask_the_person(photo)                      # then trust.record("tag_photo", "photo-17", "clean", "yes")

The default setup opens nothing: Trust(store) has no kinds, so everything asks.

record() and resume() belong in the code that handles the person's own answer. Never offer them to the agent as tools.
"""
from __future__ import annotations

import fnmatch
import hashlib
import hmac
import json
import math
import sqlite3
import threading
import time
import unicodedata
from contextlib import closing
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping

from . import words as _words

VERDICTS = ("clean", "edited", "rejected")
ALL = "*"
_WHAT = (*VERDICTS, "alone", "revoke", "resume")
_FIELDS = {"what": str, "kind": str, "ref": str, "note": str}


class TrustError(Exception):
    """The decision was NOT recorded. Never swallow this for an edited or rejected item."""


@dataclass(frozen=True)
class Answer:
    """What decide() says. It is true only when the action may go alone, so `if trust.decide(...)` is safe."""
    alone: bool
    code: str
    reason: str

    def __bool__(self) -> bool:
        return self.alone is True


@dataclass(frozen=True)
class Rule:
    """How one kind earns trust. `clean_in_a_row` has no default on purpose: choosing it is your decision."""
    clean_in_a_row: int
    sample_every: int = 6              # 1 in this many still goes to the person
    max_age_days: float = 45           # lapses when the person passed none for this long
    same_moment_s: float = 30          # yeses closer together than this are one decision (ten clicks at once are not ten checks)
    was: tuple = ()                    # earlier names of this kind: its closings and used references come along;
                                       # keep the new name when you roll back, the old one does not see its log

    def __post_init__(self):
        for name, low in (("clean_in_a_row", 1), ("sample_every", 2)):
            v = getattr(self, name)
            if type(v) is not int or v < low:
                raise ValueError("%s must be a whole number of at least %d" % (name, low))
        for name in ("max_age_days", "same_moment_s"):
            v = getattr(self, name)
            if type(v) not in (int, float) or not math.isfinite(v) or v < 0 or (name == "max_age_days" and v == 0):
                raise ValueError("%s must be a positive number" % name)
        if isinstance(self.was, str):
            raise ValueError("was must be a list of names, not one string")


def _norm(text: Any) -> str:
    """One spelling for names and references: "Pay ", "PAY" and a "pay" with a hidden character are the same."""
    if not isinstance(text, str):
        raise ValueError("kind and ref must be text, not %s" % type(text).__name__)
    text = "".join(c for c in unicodedata.normalize("NFKC", text) if unicodedata.category(c) != "Cf")
    text = " ".join(text.casefold().split())
    if not text:
        raise ValueError("kind and ref must not be empty")
    return text


def _names(items: Iterable, what: str) -> tuple:
    if isinstance(items, (str, bytes)):
        raise ValueError("%s must be a list of names, not one string" % what)
    return tuple(_norm(x) for x in items)


class Trust:
    def __init__(self, store: Any, kinds: Mapping[str, Rule] | None = None, never: Iterable[str] | None = None,
                 confirm_check: Callable[[str], Any] | None = None, key: bytes = b"",
                 clock: Callable[[], float] = time.time):
        """store          SqliteStore, MemoryStore or your own (see check_store)
        kinds          {name: Rule}; a kind that is not listed always asks
        never          names or patterns ("*delete*") that never open; must be given as soon as `kinds` is
        confirm_check  decides whether the words passed to record(..., "clean", words) are a go-ahead; the default accepts
                       only go words and fillers, as the send gate does. For a button, pass your own check.
        key            secret for the log's checksums: without it, whoever can write the file can also forge it"""
        if kinds and never is None:
            raise ValueError("say which kinds may never open: never=[...] (payments, signing, deletion)")
        self.store, self.clock, self._key = store, clock, bytes(key)
        self.never = _names(never or (), "never")
        self._confirm = confirm_check or (lambda w: _words.only_words(w, _words.GO_WORDS))
        self._rules: dict = {}
        self._now_called: dict = {}
        for name, rule in (kinds or {}).items():
            if not isinstance(rule, Rule):
                raise ValueError("kinds must map a name to a Rule")
            name = _norm(name)
            for n in (name, *_names(rule.was, "was")):
                if n == ALL:
                    raise ValueError('"*" is not a kind')
                if n in self._now_called:
                    raise ValueError("kind %r is listed twice" % n)
                self._now_called[n] = name
            self._rules[name] = rule

    # ---- the question ----------------------------------------------------------------------------------------
    def decide(self, kind: str, ref: str) -> Answer:
        """May this one item go alone? Never raises. A yes is already written to the log when you get it."""
        out: list = []

        def build(rows, head):
            events, now = self._read(rows, head), self._now()
            out[:] = [self._judge(events, now, kind, ref)]
            if not out[0]:
                return None
            return self._seal(rows, "alone", self._current(_norm(kind)), _norm(ref), out[0].reason, now)

        try:
            self.store.append(build)
            return out[0]
        except _Damaged as e:
            return Answer(False, "record_damaged", "%s; ask, and start a new log file" % e)
        except Exception as e:  # noqa: BLE001 - whatever broke, the answer is ask, and it says so
            return Answer(False, "cannot_tell", "%s: ask" % type(e).__name__)

    def status(self, kind: str) -> dict:
        """Where a kind stands, for a screen: {"kind", "open", "code", "reason", "streak", "needed"}. Writes nothing."""
        out = {"kind": kind, "open": False, "code": "cannot_tell", "reason": "", "streak": 0, "needed": None}
        try:
            events, now = self._read(*self.store.read()), self._now()
            a = self._judge(events, now, kind, None)
            name = self._current(_norm(kind))
            rule = self._rules.get(name)
            out.update(open=bool(a), code=a.code, reason=a.reason)
            if rule:
                out.update(streak=self._walk(events, name, rule)["streak"], needed=rule.clean_in_a_row)
        except Exception as e:  # noqa: BLE001
            out.update(code="record_damaged" if isinstance(e, _Damaged) else "cannot_tell", reason=str(e) or type(e).__name__)
        return out

    # ---- what the person did ---------------------------------------------------------------------------------
    def record(self, kind: str, ref: str, verdict: str, owner_words: str = "") -> None:
        """The person's decision on one item: "clean" (passed unchanged), "edited" or "rejected".
        "clean" needs their own words. Raises TrustError when it was not recorded."""
        if verdict not in VERDICTS:
            raise TrustError("verdict must be one of %s" % ", ".join(VERDICTS))
        name = self._known(kind)
        if verdict == "clean":
            self._need_words(owner_words)
        self._write(verdict, name, ref, owner_words)

    def revoke(self, kind: str = ALL, why: str = "") -> None:
        """Close a kind (or everything) at once. It stays closed until resume()."""
        self._write("revoke", self._known(kind, True), "-", why)

    def resume(self, kind: str = ALL, owner_words: str = "") -> None:
        """Let a revoked kind earn trust again, from zero. Needs the person's own words."""
        self._need_words(owner_words)
        self._write("resume", self._known(kind, True), "-", owner_words)

    def history(self, kind: str | None = None) -> list:
        """The log, oldest first; what went alone carries the reason in "note". json.dumps() it for an export."""
        try:
            events = self._read(*self.store.read())
            want = None if kind is None else self._current(_norm(kind))
        except Exception as e:  # noqa: BLE001
            raise TrustError("cannot read the log: %s" % (e or type(e).__name__)) from e
        return [dict(e) for e in events if want is None or self._current(e["kind"]) in (want, ALL)]

    # ---- the rule --------------------------------------------------------------------------------------------
    def _judge(self, events: list, now: float, kind: str, ref: str | None) -> Answer:
        name = _norm(kind)
        called = self._current(name)
        rule = self._rules.get(called)
        family = {name, called, *(n for n, c in self._now_called.items() if c == called)}
        if any(fnmatch.fnmatchcase(n, p) for n in family for p in self.never):
            return Answer(False, "never", "%s is on the never list" % name)
        if rule is None:
            return Answer(False, "unknown_kind", "%s has no rule" % name)
        if events and now < events[-1]["ts"]:
            return Answer(False, "clock_moved_back", "the clock is behind the newest log entry")
        s = self._walk(events, called, rule)
        if s["revoked"]:
            return Answer(False, "revoked", "%s was revoked" % called)
        if s["streak"] < rule.clean_in_a_row:
            return Answer(False, "not_yet", "%d of %d clean decisions in a row" % (s["streak"], rule.clean_in_a_row))
        if now - s["last_clean"] > rule.max_age_days * 86400:
            return Answer(False, "expired", "no clean decision in the last %g days" % rule.max_age_days)
        if ref is not None and _norm(ref) in s["seen"]:
            return Answer(False, "already_seen", "%s was decided or went alone before" % ref)
        if s["alone"] >= rule.sample_every - 1:
            return Answer(False, "sample", "1 in %d goes to the person" % rule.sample_every)
        return Answer(True, "earned", "%d clean decisions in a row (%d needed), the last at %s UTC" % (
            s["streak"], rule.clean_in_a_row, time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(s["last_clean"]))))

    def _walk(self, events: list, name: str, rule: Rule) -> dict:
        """Read the log from the start. Each reference counts once, ever."""
        streak = alone = 0
        last_clean, last_seen, prev = None, None, -math.inf
        seen: set = set()
        revoked = {name: False, ALL: False}
        for e in events:
            ts, kind = e["ts"], self._current(e["kind"])
            if ts < prev:                              # the clock went back here: nothing before this point is trusted
                streak, last_clean, last_seen = 0, None, None
            prev = ts
            if kind not in revoked:
                continue
            what = e["what"]
            if what in ("revoke", "resume"):
                revoked[kind] = what == "revoke"
                streak = 0
                continue
            new = e["ref"] not in seen
            seen.add(e["ref"])
            if what == "alone":
                alone += 1
            elif what != "clean":
                streak, alone, last_seen = 0, 0, ts
            else:
                if last_clean is not None and ts - last_clean > rule.max_age_days * 86400:
                    streak = 0
                if new and (last_seen is None or ts - last_seen >= rule.same_moment_s):
                    streak, last_clean = streak + 1, ts
                if new:
                    alone = 0
                last_seen = ts
        return {"streak": streak, "alone": alone, "last_clean": last_clean, "seen": seen, "revoked": any(revoked.values())}

    # ---- the log ---------------------------------------------------------------------------------------------
    def _current(self, name: str) -> str:
        return self._now_called.get(name, name)

    def _known(self, kind: str, all_too: bool = False) -> str:
        """A decision filed under a misspelled name would leave the real kind open, so that is an error."""
        try:
            name = _norm(kind)
        except ValueError as e:
            raise TrustError(str(e)) from e
        if (all_too and name == ALL) or name in self._now_called or any(fnmatch.fnmatchcase(name, p) for p in self.never):
            return self._current(name)
        raise TrustError("unknown kind %r: nothing was recorded" % kind)

    def _need_words(self, owner_words: str) -> None:
        try:
            verdict = self._confirm(owner_words)
        except Exception as e:  # noqa: BLE001
            raise TrustError("confirm_check failed (%s): nothing was recorded" % type(e).__name__) from e
        if (verdict[0] if isinstance(verdict, tuple) and verdict else verdict) is not True:
            raise TrustError("these words are not a go-ahead: nothing was recorded")

    def _now(self) -> float:
        now = self.clock()
        if type(now) not in (int, float) or not math.isfinite(now):
            raise ValueError("the clock gave no time")
        return now

    def _write(self, what: str, kind: str, ref: str, note: str) -> None:
        def build(rows, head):
            self._read(rows, head)
            return self._seal(rows, what, kind, _norm(ref), str(note or ""), self._now())
        try:
            self.store.append(build)
        except Exception as e:  # noqa: BLE001
            raise TrustError("nothing was recorded: %s" % (e or type(e).__name__)) from e

    def _hash(self, before: str, body: str) -> str:
        return hmac.new(self._key, (before + "\n" + body).encode("utf-8", "surrogatepass"), hashlib.sha256).hexdigest()

    def _seal(self, rows: list, what: str, kind: str, ref: str, note: str, now: float) -> tuple:
        body = json.dumps({"ts": now, "what": what, "kind": kind, "ref": ref, "note": note[:2000]}, sort_keys=True)
        return body, self._hash(rows[-1][1] if rows else "", body)

    def _read(self, rows: list, head: tuple | None) -> list:
        """Every row must follow from the one before, and the last must be the one the store remembers separately."""
        before, events = "", []
        for body, mark in rows:
            if not isinstance(body, str) or not isinstance(mark, str) or not hmac.compare_digest(
                    mark.encode("utf-8", "replace"), self._hash(before, body).encode()):
                raise _Damaged("log entry %d is damaged, missing or out of order" % (len(events) + 1))
            e = json.loads(body)
            if (type(e.get("ts")) not in (int, float) or e.get("what") not in _WHAT
                    or any(type(e.get(k)) is not t for k, t in _FIELDS.items())):
                raise _Damaged("log entry %d cannot be read" % (len(events) + 1))
            events.append(e)
            before = mark
        if (tuple(head) if head else None) != ((len(rows), before) if rows else None):
            raise _Damaged("the end of the log is missing")
        return events


class _Damaged(ValueError):
    pass


# ---- storage -------------------------------------------------------------------------------------------------
# A store has two methods. rows = [(body, mark), ...] oldest first; head = (number of rows, mark of the last), or None
# when nothing was ever written. Keep head apart from the rows: it is what shows that the newest rows were removed.
#   read() -> (rows, head)
#   append(build)   call build(rows, head) and, unless it returns None, add the (body, mark) it returns and the new head.
#                   All of it under one exclusive lock, in one transaction. An exception from build leaves nothing written.

class MemoryStore:
    """For tests. Forgets everything when the process ends."""

    def __init__(self):
        self.rows, self.head, self._lock = [], None, threading.Lock()

    def read(self) -> tuple:
        with self._lock:
            return list(self.rows), self.head

    def append(self, build: Callable) -> None:
        with self._lock:
            row = build(list(self.rows), self.head)
            if row is not None:
                self.rows.append(tuple(row))
                self.head = (len(self.rows), row[1])


class SqliteStore:
    """One SQLite file, usable from several threads and processes. The whole log is read for each answer, which is fine
    for thousands of decisions; write your own store for more."""

    def __init__(self, path: str, timeout_s: float = 10):
        self.path, self.timeout_s = str(path), timeout_s
        if self.path in ("", ":memory:"):
            raise ValueError("SqliteStore needs a file; use MemoryStore for tests")
        with closing(self._db()) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS trust_log (n INTEGER PRIMARY KEY, body TEXT NOT NULL, mark TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS trust_head (one INTEGER PRIMARY KEY CHECK (one = 1), n INTEGER, mark TEXT)")
            db.execute("COMMIT")

    def _db(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=self.timeout_s, isolation_level=None)

    @staticmethod
    def _all(db: sqlite3.Connection) -> tuple:
        return (db.execute("SELECT body, mark FROM trust_log ORDER BY n").fetchall(),
                db.execute("SELECT n, mark FROM trust_head").fetchone())

    def read(self) -> tuple:
        with closing(self._db()) as db:
            db.execute("BEGIN")
            return self._all(db)

    def append(self, build: Callable) -> None:
        with closing(self._db()) as db:            # closing without COMMIT rolls back
            db.execute("BEGIN IMMEDIATE")
            rows, head = self._all(db)
            row = build(rows, head)
            if row is not None:
                db.execute("INSERT INTO trust_log (n, body, mark) VALUES (?, ?, ?)", (len(rows) + 1, *row))
                db.execute("INSERT OR REPLACE INTO trust_head (one, n, mark) VALUES (1, ?, ?)", (len(rows) + 1, row[1]))
                db.execute("COMMIT")


def check_store(make_store: Callable[[], Any], writers: int = 8) -> None:
    """Test helper for your own store: `check_store(lambda: MyStore(fresh_place))`. Raises AssertionError when it is not safe."""
    s = make_store()

    def must(ok: bool, what: str) -> None:             # not `assert`: python -O would skip it
        if not ok:
            raise AssertionError("store: " + what)

    must(_shape(s.read()) == ([], None), "a new store must be empty, with head None")
    s.append(lambda rows, head: None)
    must(_shape(s.read()) == ([], None), "a build that returns None must write nothing")
    s.append(lambda rows, head: ("a", "1"))
    must(_shape(s.read()) == ([("a", "1")], (1, "1")), "read() must give back the row and head = (1, its mark)")

    def broken(rows, head):
        raise RuntimeError("on purpose")
    try:
        s.append(broken)
    except RuntimeError:
        pass
    else:
        must(False, "an exception from build must come through")
    must(_shape(s.read()) == ([("a", "1")], (1, "1")), "an exception from build must leave nothing written")

    def slow(rows, head):
        time.sleep(0.01)
        return str(len(rows)), str(len(rows) + 1)
    failed: list = []

    def work():
        try:
            s.append(slow)
        except Exception as e:  # noqa: BLE001
            failed.append(type(e).__name__)
    threads = [threading.Thread(target=work) for _ in range(writers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    must(not failed, "append failed with several writers: %s" % failed)
    rows, head = _shape(s.read())
    must([r[0] for r in rows[1:]] == [str(i) for i in range(1, writers + 1)] and head == (writers + 1, str(writers + 1)),
         "two writers saw the same log: append must hold one exclusive lock around build")


def _shape(got: tuple) -> tuple:
    rows, head = got
    return [tuple(r) for r in rows], tuple(head) if head else None
