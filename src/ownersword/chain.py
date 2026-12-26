# SPDX-License-Identifier: MIT
"""chain.py - find out when somebody changed, removed, added or reordered an old row of an approval log.

Failure it prevents: an approval log in a plain table proves nothing. Whoever can write the file, the agent included, can
make "denied" read "yes, send it", or drop the row that shows a mistake, and nobody notices. Here every row carries a hash
over its own content and the hash of the row before it, so an edit breaks the chain at that row.

What it cannot do: somebody who rewrites the WHOLE table can also compute every hash again, and cutting off the newest rows
leaves a shorter chain that still fits. Both show only against a copy of a hash that was kept somewhere else: an anchor.

    python3 -m ownersword.chain verify gate.db                         # exit 0 fits, 1 does not, 2 could not check
    python3 -m ownersword.chain verify gate.db --anchor anchors.txt    # also against the hashes kept elsewhere
    python3 -m ownersword.chain last gate.db                           # "ID HASH" of the newest row, to keep elsewhere

The send gate (send_gate.SendGate) writes the chain by itself. For a log in another database use row_hash() when you add a
row (reading the row before and adding the new one under one exclusive lock) and check() to verify. Number the rows
1, 2, 3 ... without a gap: a gap is a missing row.

Standard library only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Iterable

BEFORE = "before-chain:"           # starts the mark of a row that was already there when the chain began
_FORMAT = "ownersword-chain-1"
_ANCHOR = re.compile(r"(\d{1,18}) ([0-9a-f]{64})")


def row_hash(before: str, row_id: int, fields: dict, old: bool = False) -> str:
    """The mark of one row: a hash over the mark of the row before ("" for the first), the row's id and its content.
    `fields` must read back from your database exactly as you wrote it (numbers, text, None).
    `old` marks a row that existed before the chain: its mark shows changes from now on, not what happened earlier."""
    body = json.dumps([_FORMAT, "old" if old else "new", before, row_id, fields], sort_keys=True, separators=(",", ":"))
    return (BEFORE if old else "") + hashlib.sha256(body.encode("ascii")).hexdigest()


@dataclass(frozen=True)
class Report:
    """What verify found. It is true only when everything fits, so `if chain.verify(...)` is safe."""
    code: str                      # ok | broken | cannot_check
    reason: str
    bad_id: int | None = None      # the first row that does not fit
    rows: int = 0                  # rows in the chain
    before_chain: int = 0          # rows from before the chain: never proven, only unchanged since it began
    last: tuple | None = None      # (id, mark) of the newest row that fits
    not_anchored: int | None = None  # rows newer than the newest anchor; None when no anchor was given

    def __bool__(self) -> bool:
        return self.code == "ok"

    @property
    def exit_code(self) -> int:
        return {"ok": 0, "broken": 1}.get(self.code, 2)


def check(rows: Iterable[tuple], anchors: Iterable[tuple] | None = None, highest_id: int | None = None) -> Report:
    """Walk the whole log once. rows = (id, fields, mark), lowest id first. anchors = (id, mark) kept somewhere else.
    highest_id = the highest id your database ever gave out, when it remembers that."""
    kept: dict = {}
    for i, mark in anchors or ():
        kept.setdefault(i, set()).add(mark)
    newest_anchor = max(kept, default=None)
    before, last_id, chained, old_rows, newer = "", None, 0, 0, 0

    def bad(row_id, reason: str) -> Report:
        return Report("broken", reason, row_id, chained, old_rows, (last_id, before) if last_id is not None else None)

    if anchors is not None and not kept:
        return Report("cannot_check", "the anchor holds no readable hash")
    for row_id, fields, mark in rows:
        old = isinstance(mark, str) and mark.startswith(BEFORE)
        follows = (last_id or 0) + 1
        if row_id != follows and (chained or not old):     # only rows from before the chain may have gaps
            return bad(follows, "row %s is missing" % follows)
        if not isinstance(mark, str) or not mark:
            return bad(row_id, "row %s has no hash: it was not written by the log" % row_id)
        if old and chained:
            return bad(row_id, "row %s says it is from before the chain, but the chain had already begun" % row_id)
        try:
            fits = mark == row_hash(before, row_id, fields, old)
        except (TypeError, ValueError):            # a type the log never writes, a blob for example
            fits = False
        if not fits:
            return bad(row_id, "row %s was changed, or a row just before it was changed, removed, added or moved" % row_id)
        if row_id in kept and kept.pop(row_id) != {mark}:
            return bad(row_id, "row %s is not the row the anchor knows: the log was rewritten at or before it" % row_id)
        before, last_id = mark, row_id
        chained, old_rows = chained + (not old), old_rows + old
        newer += newest_anchor is not None and row_id > newest_anchor
    if kept:
        return bad(min(kept), "row %s, known to the anchor, is missing" % min(kept))
    if last_id is None and not highest_id:
        return Report("cannot_check", "the log is empty: nothing to check")
    if highest_id is not None and highest_id > (last_id or 0):
        return bad((last_id or 0) + 1, "the newest rows are missing: the database gave out ids up to %s" % highest_id)
    return Report("ok", "every row fits", None, chained, old_rows, (last_id, before), newer if newest_anchor is not None else None)


# ---- the anchor: "ID HASH" lines, only ever added to ---------------------------------------------------------

def add_anchor(path: str, row_id: int, mark: str) -> None:
    """Add one line. The blank line in front keeps it whole when a crash cut the line before it."""
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, ("\n%s %s\n" % (row_id, mark)).encode("ascii"))
    finally:
        os.close(fd)


def read_anchors(text: str) -> list:
    """[(id, mark)] of every whole line; a line cut by a crash is skipped."""
    found = (_ANCHOR.fullmatch(line.strip()) for line in text.splitlines())
    return [(int(m[1]), m[2]) for m in found if m]


# ---- the audit table of the send gate (SQLite) ---------------------------------------------------------------

_COLUMNS = ("draft_id", "ts", "event", "detail")


def _fields(row: Any) -> dict:
    return dict(zip(_COLUMNS, row))


def _sha(*values: Any) -> str:
    return hashlib.sha256(json.dumps(values, separators=(",", ":"), default=repr).encode("ascii")).hexdigest()


_RECORD = ("tool", "caller", "args", "args_hash", "preview", "created_at")


def draft_mark(draft: Any) -> str:
    """What the log keeps of a draft when it is made, so that a draft edited later shows. draft = its row, by column name."""
    return "record:" + _sha(*(draft[c] for c in _RECORD))


def words_detail(words: str) -> str:
    """What the "claimed" row keeps of the owner's words: the words, and for a very long text a hash over all of it."""
    return words if len(words) <= 1900 else "%s... sha256:%s" % (words[:1900], _sha(words))


def _outcome(draft: Any) -> str:
    return "outcome:" + _sha(draft["owner_confirm"], draft["sent_at"])


# event -> (the state the draft must be in, the state it gets)
_STEPS = {"drafted": (None, "draft"), "claimed": ("draft", "sending"), "sent": ("sending", "sent"),
          "failed": ("sending", "failed")}
_KEPT, _STARTED = "kept_draft", "chain_started"    # written by upgrade(), marked as from before the chain


class _Drafts:
    """Follows every draft through the log, then compares the drafts themselves with what the log says about them."""

    def __init__(self):
        self.said: dict = {}                       # draft_id -> what the log says
        self.wrong: tuple | None = None            # (log row, reason) of the first step that cannot be
        self.helpers = 0                           # rows upgrade() added

    def note(self, row_id: int, f: dict, mark: Any) -> None:
        i, event, detail = f["draft_id"], f["event"], f["detail"]
        if str(mark).startswith(BEFORE):
            self.helpers += event in (_KEPT, _STARTED)
            if event == _KEPT:
                state, record, outcome = detail.rsplit(" ", 2)
                self.said[i] = {"row": row_id, "state": state, "record": record, "outcome": outcome}
            return
        if event not in _STEPS:
            return
        must, state = _STEPS[event]
        d = self.said.get(i, {})
        if d.get("state") != must:
            self.wrong = self.wrong or (row_id, "draft %s was %s when the log says it was %s" % (
                i, event, "already %r" % d["state"] if d else "never drafted"))
            return
        d = self.said.setdefault(i, d)
        d.update(row=row_id, state=state)
        if event == "drafted":
            d.update(record=detail.rpartition(" ")[2], words=None, sent_at=None)
        else:
            d.pop("outcome", None)
        if event == "claimed":
            d.update(words=detail, sent_at=None)
        elif event == "sent":
            d["sent_at"] = f["ts"]

    def compare(self, db: sqlite3.Connection) -> tuple | None:
        """(log row, reason) of the first draft that is not what the log says. A draft you deleted is no error."""
        if self.wrong:
            return self.wrong
        for draft in _named(db.execute("SELECT * FROM outbound_drafts ORDER BY draft_id")):
            i, d, words = draft["draft_id"], self.said.get(draft["draft_id"]), draft["owner_confirm"]
            if d is None:
                return None, "draft %s is not in the log" % i
            if d["record"] != draft_mark(draft):
                return d["row"], "draft %s is not the one that was logged: its content was changed" % i
            if draft["state"] != d["state"]:
                return d["row"], "draft %s says %r, the log says %r" % (i, draft["state"], d["state"])
            if "outcome" in d:
                if d["outcome"] != _outcome(draft):
                    return d["row"], "the owner's words or the time on draft %s were changed" % i
            elif (words if words is None else words_detail(str(words))) != d["words"]:
                return d["row"], "the owner's words on draft %s are not the ones that were logged" % i
            elif draft["sent_at"] != d["sent_at"]:
                return d["row"], "the time draft %s was sent is not the one that was logged" % i
        return None


def _named(cur: sqlite3.Cursor) -> Iterable[dict]:
    names = [c[0] for c in cur.description]
    return (dict(zip(names, row)) for row in cur)


def refusal(db: sqlite3.Connection, draft: dict) -> tuple | None:
    """(code, message) when the log speaks against approving this draft now: it was approved before, or it is not the draft
    that was logged. Ask it inside the transaction that approves."""
    record = None
    for event, detail in map(tuple, db.execute("SELECT event, detail FROM audit WHERE draft_id = ? ORDER BY id",
                                               (draft["draft_id"],))):
        if event in ("claimed", "sent", "failed"):
            return "draft_already_used", "draft %d was used before, the log says; make a new draft" % draft["draft_id"]
        if event == "drafted":
            record = detail.rpartition(" ")[2]
        elif event == _KEPT:
            record = detail.rsplit(" ", 2)[1]
    if record != draft_mark(draft):
        return "draft_not_as_logged", "draft %d is not the one that was logged; make a new draft" % draft["draft_id"]
    return None


def _highest(db: sqlite3.Connection) -> int:
    """The highest id ever given out. SQLite keeps it apart from the rows, so it survives when the newest are deleted."""
    seq = db.execute("SELECT seq FROM sqlite_sequence WHERE name = 'audit'").fetchone()
    top = db.execute("SELECT max(id) FROM audit").fetchone()
    return max(seq[0] if seq and isinstance(seq[0], int) else 0, top[0] or 0)


def append(db: sqlite3.Connection, draft_id: int | None, ts: float, event: str, detail: str) -> tuple:
    """Add one row and return (id, mark). The caller must hold the write lock (BEGIN IMMEDIATE), or two writers could both
    follow the same row. A log that is already broken stays broken: verify names the first bad row, writing goes on."""
    before = db.execute("SELECT hash FROM audit ORDER BY id DESC LIMIT 1").fetchone()
    row_id = _highest(db) + 1
    row = (draft_id, float(ts), event, detail)
    mark = row_hash(str(before[0] or "") if before else "", row_id, _fields(row))
    db.execute("INSERT INTO audit (id, draft_id, ts, event, detail, hash) VALUES (?, ?, ?, ?, ?, ?)", (row_id, *row, mark))
    return row_id, mark


def upgrade(db: sqlite3.Connection) -> None:
    """Move an audit table from before 0.5.0 over, all or nothing. Every row stays, marked as from before the chain. After
    them come one row per draft (how it looked at this moment) and "chain_started", which closes the old part."""
    def ready() -> bool:
        return any(c[1] == "hash" for c in db.execute("PRAGMA table_info(audit)"))
    if ready():
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        if not ready():                            # another process may have done it while we waited for the lock
            db.execute("ALTER TABLE audit ADD COLUMN hash TEXT")
            before, row_id, now = "", _highest(db), time.time()
            for row in db.execute("SELECT id, draft_id, ts, event, detail FROM audit ORDER BY id").fetchall():
                before = row_hash(before, row[0], _fields(tuple(row)[1:]), old=True)
                db.execute("UPDATE audit SET hash = ? WHERE id = ?", (before, row[0]))
            helpers = [(d["draft_id"], _KEPT, "%s %s %s" % (d["state"], draft_mark(d), _outcome(d)))
                       for d in _named(db.execute("SELECT * FROM outbound_drafts ORDER BY draft_id"))]
            for draft_id, event, detail in [*helpers, (None, _STARTED, "")]:
                row_id, row = row_id + 1, (draft_id, now, event, detail)
                before = row_hash(before, row_id, _fields(row), old=True)
                db.execute("INSERT INTO audit (id, draft_id, ts, event, detail, hash) VALUES (?, ?, ?, ?, ?, ?)",
                           (row_id, *row, before))
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise


def verify(db_path: str, anchors: Iterable[tuple] | None = None) -> Report:
    """Check the audit table of a send gate, and its drafts against it. Changes nothing and never raises: what cannot be read is "cannot_check"."""
    try:
        if not os.path.isfile(db_path):
            return Report("cannot_check", "no such file: %s" % db_path)
        # mode=rw, not ro: after a crash SQLite must first finish its own roll-back; it never creates a file
        with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=rw", uri=True, timeout=10,
                                     isolation_level=None)) as db:
            db.execute("BEGIN")                    # one moment for all reads, also while others write
            have = {c[1] for c in db.execute("PRAGMA table_info(audit)")}
            if not have:
                return Report("cannot_check", "no audit table in %s" % db_path)
            if "hash" not in have:
                return Report("cannot_check", "this log has no chain yet: open it once with ownersword 0.5.0 or newer")
            rows = db.execute("SELECT id, hash, draft_id, ts, event, detail FROM audit ORDER BY id")
            drafts = _Drafts()

            def walk():
                for row_id, mark, *rest in rows:
                    fields = _fields(rest)
                    yield row_id, fields, mark
                    drafts.note(row_id, fields, mark)   # reached only when check() found this row good
            report = check(walk(), anchors, _highest(db))
            report = replace(report, before_chain=report.before_chain - drafts.helpers)
            wrong = drafts.compare(db) if report else None
            return replace(report, code="broken", bad_id=wrong[0], reason=wrong[1]) if wrong else report
    except Exception as e:  # noqa: BLE001 - "could not check" must never look like "fits"
        return Report("cannot_check", "%s: %s" % (type(e).__name__, e))


def main(argv: list | None = None) -> int:
    p = argparse.ArgumentParser(prog="python3 -m ownersword.chain",
                                description="Exit code: 0 every row fits, 1 it does not, 2 could not check.")
    p.add_argument("what", choices=("verify", "last"))
    p.add_argument("db", help="the send gate's database file")
    p.add_argument("--anchor", help='file with "ID HASH" lines kept somewhere else, or - for standard input')
    a = p.parse_args(argv)
    anchors = None
    if a.anchor:                                   # read before the log: a row is anchored only after it was written
        try:
            anchors = read_anchors(sys.stdin.read() if a.anchor == "-" else
                                   Path(a.anchor).read_text(encoding="ascii", errors="replace"))
        except OSError as e:
            print("CANNOT CHECK: anchor: %s" % e, file=sys.stderr)
            return 2
    r = verify(a.db, anchors)
    if not r:
        print("%s: %s" % ("BROKEN" if r.code == "broken" else "CANNOT CHECK", r.reason), file=sys.stderr)
    elif a.what == "last":
        print("%s %s" % r.last)
    else:
        print("OK: %d rows fit, the newest is %s %s" % (r.rows, *r.last))
        if r.before_chain:
            print("%d older rows are from before the chain: NOT proven, only unchanged since the chain began" % r.before_chain)
        print("no anchor given: a rewritten table or missing newest rows would not show" if r.not_anchored is None else
              "%d rows are newer than the anchor: if they were cut off or rewritten, that would not show" % r.not_anchored)
    return r.exit_code


if __name__ == "__main__":
    sys.exit(main())
