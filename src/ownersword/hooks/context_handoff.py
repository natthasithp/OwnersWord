#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""context_handoff.py - Claude Code UserPromptSubmit hook that notices a session has grown too long.

Failure it prevents: one session keeps taking new, unrelated tasks until its context is nearly full.
Automatic compaction then drops details halfway through real work, and later answers get worse.
Nobody decided to move on; the session just kept growing.

What it does: on every prompt it reads the newest main-thread usage figures from the transcript
(input + cache read + cache creation tokens). At or above the threshold it adds one note to the
agent's context: finish a follow-up here, but if the new message starts a different task, write a
short hand-off and suggest a fresh session instead of starting it in this one. It never blocks.

With CONTEXT_HANDOFF_NOTE_DIR set, it also writes `<dir>/<session_id>.md` with the facts the next
session needs to find its way back (token count, working directory, transcript path, time) and asks
the agent to add the state, the next steps and the open questions to that file.

Environment:
  CONTEXT_HANDOFF_AT        token threshold (default 150000)
  CONTEXT_HANDOFF_NOTE_DIR  folder for hand-off notes (no note file when unset)
  CONTEXT_HANDOFF_ADVICE    replaces the advice text ({tokens} and {note} are filled in)
  CONTEXT_HANDOFF_LOG       optional log file path (no log when unset)

Fails open: any internal error means exit 0 with no output.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sys

TAIL_BYTES = 4 * 1024 * 1024

ADVICE = (
    "This session's context is about {tokens} tokens. If the new message continues the current task, "
    "carry on here. If it starts a different task, do not start it in this session: write a short "
    "hand-off (what was done, what is left, open questions){note} and suggest that the user open a "
    "fresh session for the new task."
)


def _cfg(name: str, default: str) -> str:
    v = os.environ.get(name)
    return default if v is None or v == "" else v


def _log(msg: str) -> None:
    path = os.environ.get("CONTEXT_HANDOFF_LOG")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            ts = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
            fh.write("%s %s\n" % (ts, msg))
    except OSError:
        sys.stderr.write("context_handoff: log write failed\n")


def tokens_of(entry: dict) -> int | None:
    """Pure: context size of one transcript line, or None when it is not a main-thread assistant turn."""
    if not isinstance(entry, dict) or entry.get("type") != "assistant" or entry.get("isSidechain"):
        return None
    usage = (entry.get("message") or {}).get("usage") or {}
    keys = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    if not any(k in usage for k in keys):
        return None
    return sum(int(usage.get(k) or 0) for k in keys)


def context_tokens(path: str) -> int:
    """Context size at the newest main-thread assistant turn (0 when unknown)."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            fh.seek(max(0, size - TAIL_BYTES))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return 0
    for line in reversed(lines):
        try:
            n = tokens_of(json.loads(line))
        except ValueError:
            continue
        if n is not None:
            return n
    return 0


def advice(tokens: int, threshold: int, note_path: str | None = None) -> str | None:
    """Pure: the note to add to the agent's context, or None below the threshold."""
    if threshold <= 0 or tokens < threshold:
        return None
    note = (" and save it in %s" % note_path) if note_path else ""
    return _cfg("CONTEXT_HANDOFF_ADVICE", ADVICE).replace("{tokens}", str(tokens)).replace("{note}", note)


def write_note(folder: str, session_id: str, tokens: int, cwd: str, transcript: str) -> str:
    """Create the hand-off note skeleton once (an existing note is never overwritten) and return its path."""
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", session_id or "session")[:80]
    path = os.path.join(folder, "%s.md" % safe)
    os.makedirs(folder, exist_ok=True)
    if not os.path.exists(path):
        ts = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("# Hand-off\n\n- session: %s\n- context tokens: %d\n- working directory: %s\n"
                     "- transcript: %s\n- written: %s\n\n## State\n\n## Next steps\n\n## Open questions\n"
                     % (session_id or "?", tokens, cwd or "?", transcript or "?", ts))
    return path


def main() -> int:
    try:
        data = json.load(sys.stdin)
        threshold = int(_cfg("CONTEXT_HANDOFF_AT", "150000"))
        transcript = str(data.get("transcript_path") or "")
        tokens = context_tokens(transcript) if transcript else 0
        if tokens < threshold:
            return 0
        note_path = None
        folder = os.environ.get("CONTEXT_HANDOFF_NOTE_DIR")
        if folder:
            note_path = write_note(folder, str(data.get("session_id") or ""), tokens,
                                   str(data.get("cwd") or ""), transcript)
        text = advice(tokens, threshold, note_path)
        if not text:
            return 0
        _log("advise session=%s tokens=%d" % (data.get("session_id", "?"), tokens))
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": "context_handoff: %s" % text,
        }}))
    except Exception as e:  # noqa: BLE001 - a broken hook must never block work
        _log("error %s" % type(e).__name__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
