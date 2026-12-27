# SPDX-License-Identifier: MIT
"""send_gate.py - a two-call draft / confirm gate for tools that act on the outside world.

Failure it prevents: an AI agent with a "send email" (or pay, or delete) tool sends on the first call -
on a misread instruction, a prompt injection, or the wrong arguments - before any human saw what would
go out. Here every gated tool runs in two calls:

  call 1 (no draft_id)   -> stores the arguments, returns {"draft_id", "preview"}; nothing is executed
  call 2 (draft_id + owner_confirm, same arguments) -> checks, then executes exactly once

Call 2 is refused as {"ok": False, "error": <code>}, first match wins:
  bad_draft_id, draft_not_found, draft_wrong_tool, draft_failed, draft_already_used, draft_expired,
  draft_args_changed, owner_confirm_missing, confirm_rejected

Exactly one caller can claim a draft (UPDATE ... WHERE state = 'draft'), and what runs is the stored draft. The draft's row
is the record: what, when, the human's words, and how it ended. If the claim cannot be saved the database error comes
through and nothing was executed.

The gate cannot know WHO wrote owner_confirm. In Claude Code, hooks.owner_typed_confirm checks that against the
transcript; elsewhere your own code must take the words from the human, never from the agent.

Standard library only (sqlite3). Each call opens its own connection, so several processes can share one database file.
"""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Callable

from . import words as _words

DAY = 24 * 3600
GATE_KEYS = ("draft_id", "owner_confirm")
SCHEMA = """
CREATE TABLE IF NOT EXISTS outbound_drafts (
    draft_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    tool          TEXT    NOT NULL,
    caller        TEXT    NOT NULL DEFAULT '',
    args          TEXT    NOT NULL,                  -- canonical JSON of the call-1 arguments
    args_hash     TEXT    NOT NULL DEFAULT '',       -- unused since 0.6.0; kept so that older files still open
    preview       TEXT    NOT NULL DEFAULT '',
    state         TEXT    NOT NULL DEFAULT 'draft',  -- draft | sending | sent | failed
    owner_confirm TEXT,
    created_at    REAL    NOT NULL,
    sent_at       REAL
)"""

PreviewFn = Callable[[dict], str]
ActionFn = Callable[[dict], Any]
ConfirmCheck = Callable[[str], Any]


def canonical_args(args: dict) -> str:
    """The arguments without the gate's own two, as text: the same text means the same action."""
    return json.dumps({k: v for k, v in args.items() if k not in GATE_KEYS}, sort_keys=True, ensure_ascii=False, default=str)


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
    return {"ok": False, "error": code, "message": message, **extra}


class SendGate:
    def __init__(self, db_path: str, ttl_s: float = DAY, confirm_check: ConfirmCheck | None = None,
                 clock: Callable[[], float] = time.time):
        """confirm_check(owner_confirm) -> True, or (False, why). Default: a plain go-ahead (words.GO_WORDS) that names this
        draft's number, or no number at all, and whose word fits the tool ("send" is no order to pay: words.misfit)."""
        self.db_path = db_path
        self.ttl_s = ttl_s
        self.confirm_check = confirm_check
        self.clock = clock
        with self._db() as db:
            db.execute(SCHEMA)

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.db_path, timeout=10, isolation_level=None)  # autocommit
        db.row_factory = sqlite3.Row
        try:
            yield db
        finally:
            db.close()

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
        clean = {k: v for k, v in args.items() if k not in GATE_KEYS}
        text, preview = canonical_args(clean), str(preview_fn(clean))
        with self._db() as db:
            draft_id = db.execute("INSERT INTO outbound_drafts (tool, caller, args, args_hash, preview, created_at) "
                                  "VALUES (?, ?, ?, '', ?, ?)", (tool, caller, text, preview, self.clock())).lastrowid
        return {"ok": True, "draft_id": draft_id, "preview": preview,
                "next": "Show the human the preview and its number (%d). To execute, call again with the same arguments plus "
                        "draft_id and owner_confirm (their own typed words)." % draft_id}

    def _check(self, confirm: str, draft_id: int, tool: str) -> tuple:
        if self.confirm_check is None:
            wrong = _words.misfit(confirm, tool)
            if wrong:
                return False, "'%s' does not fit the action of %s; a general word such as 'yes' or 'approve' does" % (wrong, tool)
            named = _words.numbers(confirm)
            ok = _words.only_words(confirm, _words.GO_WORDS) and (not named or str(draft_id) in named)
            return ok, "owner_confirm is not a plain go-ahead for draft %d" % draft_id
        verdict = self.confirm_check(confirm)
        return verdict if isinstance(verdict, tuple) else (bool(verdict), "confirm_check said no")

    def _confirm(self, tool: str, args: dict, action_fn: ActionFn) -> dict:
        try:
            draft_id = int(args["draft_id"])
        except (TypeError, ValueError):
            draft_id = 0
        if draft_id <= 0:
            return _err("bad_draft_id", "draft_id must be a positive integer from call 1")
        confirm = str(args.get("owner_confirm") or "").strip()
        row = self.draft(draft_id)
        if row is None:
            return _err("draft_not_found", "no draft %d" % draft_id)
        if row["tool"] != tool:
            return _err("draft_wrong_tool", "draft %d belongs to %s" % (draft_id, row["tool"]))
        if row["state"] == "failed":
            return _err("draft_failed", "draft %d failed before; make a new draft" % draft_id)
        if row["state"] != "draft":
            return _err("draft_already_used", "draft %d is %s" % (draft_id, row["state"]))
        if self.clock() - row["created_at"] > self.ttl_s:
            return _err("draft_expired", "draft %d is older than %ds; make a new draft" % (draft_id, self.ttl_s))
        if canonical_args(args) != row["args"]:
            return _err("draft_args_changed", "arguments differ from draft %d; make a new draft" % draft_id)
        if not confirm:
            return _err("owner_confirm_missing", "owner_confirm = the human's own words approving the draft")
        ok, why = self._check(confirm, draft_id, tool)
        if not ok:
            return _err("confirm_rejected", str(why))
        with self._db() as db:
            claimed = db.execute("UPDATE outbound_drafts SET state = 'sending', owner_confirm = ? "
                                 "WHERE draft_id = ? AND state = 'draft'", (confirm, draft_id)).rowcount
        if claimed != 1:
            return _err("draft_already_used", "draft %d was claimed by another call" % draft_id)
        try:
            out = {"ok": True, "draft_id": draft_id, "result": action_fn(json.loads(row["args"]))}
        except Exception as e:  # noqa: BLE001 - returned, not swallowed
            out = _err("action_failed", "%s: %s" % (type(e).__name__, e), draft_id=draft_id)
        try:
            with self._db() as db:
                db.execute("UPDATE outbound_drafts SET state = ?, sent_at = ? WHERE draft_id = ?",
                           ("sent", self.clock(), draft_id) if out["ok"] else ("failed", None, draft_id))
        except sqlite3.Error as e:              # the action ran: tell its real result; the draft stays "sending", never runs twice
            out["log_error"] = "%s: %s" % (type(e).__name__, e)
        return out

    def gated(self, tool_name: str, preview_fn: PreviewFn, action_fn: ActionFn) -> Callable[..., dict]:
        """Wrap one tool: the returned function takes the tool's arguments (+ draft_id / owner_confirm)."""
        def tool(caller: str = "", **args) -> dict:
            return self.call(tool_name, args, preview_fn, action_fn, caller=caller)
        tool.__name__ = tool_name
        return tool
