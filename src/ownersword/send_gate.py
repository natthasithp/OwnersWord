# SPDX-License-Identifier: MIT
"""send_gate.py - a two-call draft / confirm gate for tools that act on the outside world.

Failure it prevents: an AI agent with a "send email" (or pay, or delete) tool sends on the first call -
on a misread instruction, a prompt injection, or the wrong arguments - before any human saw what would
go out. Here every gated tool runs in two calls:

  call 1 (no draft_id)   -> stores the arguments, returns {"draft_id", "preview"}; nothing is executed
  call 2 (draft_id + owner_confirm, same arguments) -> checks, then executes exactly once

Checks on call 2, in order (the first that fails is returned as {"ok": False, "error": <code>}):
  bad_draft_id, draft_not_found, draft_wrong_tool, draft_already_used / draft_failed, draft_expired,
  draft_args_changed, owner_confirm_missing, too_fast, confirm_rejected (pluggable confirm_check)
then an atomic claim (UPDATE ... SET state='sending' WHERE state='draft'; exactly one caller wins). In the same
transaction the log is asked: a draft it says was used before is draft_already_used, one that was edited since it was
logged is draft_not_as_logged. Then
the action, and state sent / failed.

Every event is written to the audit table, each row chained to the one before (chain.py), in the same transaction as the
state it belongs to. So when the log cannot be written:
  drafting           there is no draft; the answer is "log_failed"
  before the action  nothing is executed; the confirm returns "log_failed" and the draft stays valid
  a refusal          it stays a refusal, with "log_error" in the answer
  after the action   it did happen, so the answer is still its result, with "log_error"; the draft stays "sending" and
                     can never run twice

`too_fast` leaves the draft valid: a confirm that arrives seconds after the draft cannot have been read
by a human, but the human may still confirm it properly a moment later.

Standard library only (sqlite3). Each call opens its own connection, so several processes can share one
database file.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Callable

from . import chain as _chain
from . import words as _words

SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema.sql")
GATE_KEYS = ("draft_id", "owner_confirm")

PreviewFn = Callable[[dict], str]
ActionFn = Callable[[dict], Any]
ConfirmCheck = Callable[[str], Any]

LOG = logging.getLogger(__name__)


def canonical_args(args: dict) -> dict:
    return {k: v for k, v in (args or {}).items() if k not in GATE_KEYS}


def args_hash(args: dict) -> str:
    blob = json.dumps(canonical_args(args), sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def word_list_check(words, also=()) -> ConfirmCheck:
    """A confirm_check that accepts owner_confirm only when it is one of `words` plus fillers ("please", "it", "now", a number)
    and nothing else. `also` = further text you allow next to them. "send me the picture" and "don't send" are refused."""
    wanted, extra = [w for w in words if w], tuple(also)

    def check(owner_confirm: str):
        if _words.only_words(owner_confirm, wanted, extra):
            return True
        return False, "owner_confirm is not just one of the accepted words"
    return check


def _err(code: str, message: str, **extra) -> dict:
    out = {"ok": False, "error": code, "message": message}
    out.update(extra)
    return out


def _storable(text: str) -> str:
    """Half a character (a lone surrogate) cannot be stored; it must not be the reason an approval is not recorded."""
    return text.encode("utf-8", "replace").decode("utf-8")


def _why(e: Exception) -> str:
    return "%s: %s" % (type(e).__name__, e)


class SendGate:
    def __init__(self, db_path: str, ttl_s: float = 3600, min_age_s: float = 10,
                 confirm_check: ConfirmCheck | None = None, clock: Callable[[], float] = time.time,
                 anchor: str | Callable[[int, str], Any] | None = None):
        """anchor = where to keep the newest hash of the audit log, somewhere this program's user cannot rewrite: a file
        path (one line is added per event) or your own function(row_id, hash). See chain.py for what it is good for."""
        self.anchor = anchor
        self.db_path = db_path
        self.ttl_s = ttl_s
        self.min_age_s = min_age_s
        self.confirm_check = confirm_check
        self.clock = clock
        with self._db() as db, open(SCHEMA_PATH, encoding="utf-8") as fh:
            db.executescript(fh.read())
            _chain.upgrade(db)

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.db_path, timeout=10, isolation_level=None)  # autocommit
        db.row_factory = sqlite3.Row
        try:
            yield db
        finally:
            db.close()

    @contextmanager
    def _write(self):
        """One transaction for a change of state and its log row: both are saved, or neither. Yields (db, log)."""
        newest = None

        def log(draft_id, event: str, detail: str = "", ts: float | None = None) -> None:
            nonlocal newest
            newest = _chain.append(db, draft_id, self.clock() if ts is None else ts, event, _storable(detail[:2000]))

        with self._db() as db:                 # closing without COMMIT rolls back
            db.execute("BEGIN IMMEDIATE")
            yield db, log
            db.execute("COMMIT")
        if newest and self.anchor is not None:
            try:
                if callable(self.anchor):
                    self.anchor(*newest)
                else:
                    _chain.add_anchor(self.anchor, *newest)
            except Exception as e:  # noqa: BLE001 - the row is saved; the next anchor covers this row too
                LOG.warning("audit row %d was saved but not anchored: %s: %s", newest[0], type(e).__name__, e)

    def verify_log(self, anchors=None) -> _chain.Report:
        """Is the audit log still what was written? True-ish when it is; `.bad_id` and `.reason` name the first bad row.
        anchors = [(id, hash), ...] kept elsewhere; by default the anchor file, when the gate has one."""
        if anchors is None and self.anchor is not None and not callable(self.anchor):
            try:
                with open(self.anchor, encoding="ascii", errors="replace") as fh:
                    anchors = _chain.read_anchors(fh.read())
            except OSError as e:
                return _chain.Report("cannot_check", "anchor: %s" % e)
        return _chain.verify(self.db_path, anchors)

    def audit_log(self, draft_id=None) -> list:
        with self._db() as db:
            if draft_id is None:
                rows = db.execute("SELECT * FROM audit ORDER BY id").fetchall()
            else:
                rows = db.execute("SELECT * FROM audit WHERE draft_id = ? ORDER BY id", (draft_id,)).fetchall()
        return [dict(r, before_chain=str(r["hash"] or "").startswith(_chain.BEFORE)) for r in rows]

    def draft(self, draft_id: int) -> dict | None:
        with self._db() as db:
            row = db.execute("SELECT * FROM outbound_drafts WHERE draft_id = ?", (draft_id,)).fetchone()
        return dict(row) if row else None

    # ---- the two calls -------------------------------------------------------------------------
    def call(self, tool: str, args: dict, preview_fn: PreviewFn, action_fn: ActionFn, caller: str = "") -> dict:
        args = dict(args or {})
        if args.get("draft_id") in (None, ""):
            return self._create(tool, args, preview_fn, caller)
        return self._confirm(tool, args, action_fn)

    def _create(self, tool: str, args: dict, preview_fn: PreviewFn, caller: str) -> dict:
        clean = canonical_args(args)
        new = {"tool": str(tool), "caller": str(caller), "args_hash": args_hash(clean), "preview": str(preview_fn(clean)),
               "args": json.dumps(clean, sort_keys=True, ensure_ascii=False, default=str), "created_at": float(self.clock())}
        try:
            with self._write() as (db, log):
                draft_id = db.execute(
                    "INSERT INTO outbound_drafts (tool, caller, args, args_hash, preview, created_at) VALUES "
                    "(:tool, :caller, :args, :args_hash, :preview, :created_at)", new).lastrowid
                log(draft_id, "drafted", "%s %s" % (new["tool"][:200], _chain.draft_mark(new)))
        except Exception as e:  # noqa: BLE001 - told, not swallowed: there is no draft and nothing was executed
            return _err("log_failed", "the draft could not be recorded (%s), so there is none. Nothing was executed." % _why(e))
        preview = new["preview"]
        return {"ok": True, "draft_id": draft_id, "preview": preview,
                "next": "Show the preview to the human. To execute, call again with the same arguments plus "
                        "draft_id and owner_confirm (their own words)."}

    def _confirm(self, tool: str, args: dict, action_fn: ActionFn) -> dict:
        try:
            draft_id = int(args.get("draft_id"))
            if draft_id <= 0:
                raise ValueError
        except (TypeError, ValueError):
            return _err("bad_draft_id", "draft_id must be a positive integer from call 1")
        confirm = _storable(str(args.get("owner_confirm") or "").strip())
        now = self.clock()
        with self._db() as db:
            row = db.execute("SELECT * FROM outbound_drafts WHERE draft_id = ?", (draft_id,)).fetchone()

            def deny(code: str, message: str, **extra) -> dict:
                try:
                    with self._write() as (_, log):
                        log(draft_id if row else None, "denied:" + code, message)
                except Exception as e:  # noqa: BLE001 - told in the answer
                    extra["log_error"] = _why(e)
                return _err(code, message, **extra)

            if row is None:
                return deny("draft_not_found", "no draft %d" % draft_id)
            if row["tool"] != str(tool):
                return deny("draft_wrong_tool", "draft %d belongs to %s" % (draft_id, row["tool"]))
            if row["state"] == "failed":
                return deny("draft_failed", "draft %d failed before; make a new draft" % draft_id)
            if row["state"] != "draft":
                return deny("draft_already_used", "draft %d is %s" % (draft_id, row["state"]))
            if now - row["created_at"] > self.ttl_s:
                return deny("draft_expired", "draft %d is older than %ds; make a new draft" % (draft_id, self.ttl_s))
            if args_hash(args) != row["args_hash"]:
                return deny("draft_args_changed", "arguments differ from draft %d; make a new draft" % draft_id)
            if not confirm:
                return deny("owner_confirm_missing", "owner_confirm = the human's own words approving the draft")
            age = now - row["created_at"]
            if age < self.min_age_s:
                return deny("too_fast", "confirmed %.1fs after the draft; a human needs time to read it. "
                                        "The draft stays valid." % age, retry_after_s=round(self.min_age_s - age, 1))
            if self.confirm_check is not None:
                verdict = self.confirm_check(confirm)
                ok, why = (verdict if isinstance(verdict, tuple) else (bool(verdict), "confirm_check said no"))
                if not ok:
                    return deny("confirm_rejected", str(why))
            refused = "draft_already_used", "draft %d was claimed by another call" % draft_id
            try:
                with self._write() as (wdb, log):
                    now_there = wdb.execute("SELECT * FROM outbound_drafts WHERE draft_id = ? AND state = 'draft'",
                                            (draft_id,)).fetchone()
                    if now_there:                  # the arguments that run are the ones the log vouches for
                        refused = _chain.refusal(wdb, dict(now_there))
                        if not refused and now_there["args_hash"] != row["args_hash"]:
                            refused = "draft_not_as_logged", "draft %d changed while it was confirmed" % draft_id
                    if not refused:
                        stored = json.loads(now_there["args"])
                        wdb.execute("UPDATE outbound_drafts SET state = 'sending', owner_confirm = ? "
                                    "WHERE draft_id = ? AND state = 'draft'", (confirm, draft_id))
                        log(draft_id, "claimed", _chain.words_detail(confirm))
            except Exception as e:  # noqa: BLE001 - whatever went wrong, without its log row the approval does not count
                return _err("log_failed", "the approval could not be recorded (%s), so nothing was executed. "
                                          "The draft stays valid: confirm it again." % _why(e))
            if refused:
                return deny(*refused)
        try:
            result = action_fn(stored)
        except Exception as e:  # noqa: BLE001 - the failure is recorded and returned, not swallowed
            why = "%s: %s" % (type(e).__name__, e)
            return _err("action_failed", why, draft_id=draft_id, **self._finish(draft_id, "failed", why))
        return {"ok": True, "draft_id": draft_id, "result": result, **self._finish(draft_id, "sent")}

    def _finish(self, draft_id: int, state: str, detail: str = "") -> dict:
        """Record how the action ended. It already ran, so a log that fails here is told, never raised."""
        try:
            now = float(self.clock())
            with self._write() as (db, log):
                db.execute("UPDATE outbound_drafts SET state = ?, sent_at = ? WHERE draft_id = ?",
                           (state, now if state == "sent" else None, draft_id))
                log(draft_id, state, detail, now)
            return {}
        except Exception as e:  # noqa: BLE001
            LOG.error("draft %d: the action ended as %r but that could not be recorded: %s", draft_id, state, _why(e))
            return {"log_error": _why(e)}

    def gated(self, tool_name: str, preview_fn: PreviewFn, action_fn: ActionFn) -> Callable[..., dict]:
        """Wrap one tool: the returned function takes the tool's arguments (+ draft_id / owner_confirm)."""
        def tool(caller: str = "", **args) -> dict:
            return self.call(tool_name, args, preview_fn, action_fn, caller=caller)
        tool.__name__ = tool_name
        return tool
