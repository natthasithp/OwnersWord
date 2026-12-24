#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""memory_index_guard.py - Claude Code PreToolUse(Write|Edit|MultiEdit) hook that keeps MEMORY.md loadable.

Failure it prevents: Claude Code loads only the first ~200 lines / ~25 KB of the auto-memory index
(MEMORY.md) into every session. Once the index grows past that, the lines at the bottom silently stop
loading - the newest lessons are exactly the ones no session sees. Long one-line entries make it worse.

Checks (only on the index file, only on what the edit ADDS - existing lines are never judged):
  1. every new list line ("- ...") must be at most MEMIDX_LINE_MAX characters
  2. the file after the edit must stay under MEMIDX_BYTES_MAX bytes and MEMIDX_LINES_MAX lines
     (growth only: an edit that shrinks or keeps the size always passes)
  3. optional: a NEW note file written into MEMIDX_NOTES_DIR must carry frontmatter key
     MEMIDX_REQUIRE_KEY (and, if MEMIDX_REQUIRE_VALUES is set, one of those values)

Environment:
  MEMIDX_INDEX_NAME      index file name (default MEMORY.md)
  MEMIDX_PARENT_DIR      the index's parent directory name must equal this (default "memory"; empty = any)
  MEMIDX_LINE_MAX        default 180
  MEMIDX_BYTES_MAX       default 23000 (headroom under the ~25 KB load limit)
  MEMIDX_LINES_MAX       default 190
  MEMIDX_DENY_LINK_RE    optional regex for links that belong elsewhere; an edit that ADDS one is denied
  MEMIDX_DENY_LINK_HINT  where such a link goes instead (shown in the reason)
  MEMIDX_NOTES_DIR       directory whose new notes need frontmatter (optional)
  MEMIDX_REQUIRE_KEY     frontmatter key required in new notes (optional)
  MEMIDX_REQUIRE_VALUES  comma-separated allowed values for that key (optional, case-insensitive)
  MEMIDX_REQUIRE_HINT    extra sentence for that denial, e.g. where other notes belong (optional)
  MEMIDX_LOG             optional log file path

Fails open: any internal error means exit 0 with no output.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sys


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name) or default)
    except ValueError:
        return default


def _log(msg: str) -> None:
    path = os.environ.get("MEMIDX_LOG")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            ts = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
            fh.write("%s %s\n" % (ts, msg))
    except OSError:
        sys.stderr.write("memory_index_guard: log write failed\n")


def is_index(path: str) -> bool:
    name = os.environ.get("MEMIDX_INDEX_NAME") or "MEMORY.md"
    parent = os.environ.get("MEMIDX_PARENT_DIR", "memory")
    if os.path.basename(path) != name:
        return False
    return not parent or os.path.basename(os.path.dirname(os.path.abspath(path))) == parent


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return ""


def _edits(tool: str, tool_input: dict) -> list:
    """(old, new) pairs the tool would apply."""
    if tool == "MultiEdit":
        return [(str(e.get("old_string") or ""), str(e.get("new_string") or "")) for e in tool_input.get("edits") or []]
    return [(str(tool_input.get("old_string") or ""), str(tool_input.get("new_string") or ""))]


def _list_lines(text: str) -> list:
    return [ln for ln in text.splitlines() if ln.lstrip().startswith("- ")]


def new_lines(old: str, new: str, current: str) -> list:
    """Pure: list lines in `new` that are neither in `old` nor already anywhere in `current`."""
    before = set(old.splitlines()) | set(current.splitlines())
    return [ln for ln in _list_lines(new) if ln not in before]


def frontmatter(text: str) -> dict:
    """Pure: top-level `key: value` pairs of a leading --- frontmatter block."""
    m = re.match(r"^---\s*\n(.*?)\n---\s*(?:\n|$)", text, re.S)
    out: dict = {}
    if m:
        for ln in m.group(1).splitlines():
            k, sep, v = ln.partition(":")
            if sep and k.strip() and not k.startswith((" ", "\t")):
                out[k.strip()] = v.strip().strip("\"'")
    return out


def _check_note(path: str, tool: str, tool_input: dict) -> str | None:
    notes = os.environ.get("MEMIDX_NOTES_DIR")
    key = os.environ.get("MEMIDX_REQUIRE_KEY")
    if not (notes and key and tool == "Write" and path.endswith(".md")):
        return None
    # realpath: the notes folder is often reached through a symlink
    if os.path.realpath(os.path.dirname(path)) != os.path.realpath(os.path.expanduser(notes)) or os.path.exists(path):
        return None
    if os.path.basename(path) == (os.environ.get("MEMIDX_INDEX_NAME") or "MEMORY.md"):
        return None
    hint = os.environ.get("MEMIDX_REQUIRE_HINT")
    hint = ". " + hint if hint else ""
    allowed = [v.strip() for v in (os.environ.get("MEMIDX_REQUIRE_VALUES") or "").split(",") if v.strip()]
    val = frontmatter(str(tool_input.get("content") or "")).get(key)
    if val is None:
        return "a new note needs frontmatter `%s:`%s" % (key, " (one of: %s)" % ", ".join(allowed) if allowed else "") + hint
    if allowed and val.lower() not in [a.lower() for a in allowed]:
        return "frontmatter `%s: %s` is not allowed; use one of: %s" % (key, val, ", ".join(allowed)) + hint
    return None


def check(tool: str, tool_input: dict, current: str | None = None) -> str | None:
    """Pure-ish decision: a deny reason, or None. `current` = file text (read from disk when None)."""
    path = str(tool_input.get("file_path") or "")
    if not path:
        return None
    if not is_index(path):
        return _check_note(path, tool, tool_input)
    if current is None:
        current = _read(path)
    line_max = _env_int("MEMIDX_LINE_MAX", 180)
    bytes_max = _env_int("MEMIDX_BYTES_MAX", 23000)
    lines_max = _env_int("MEMIDX_LINES_MAX", 190)

    if tool == "Write":
        after = str(tool_input.get("content") or "")
        added = new_lines(current, after, "")
    else:
        after = current
        added = []
        for old, new in _edits(tool, tool_input):
            added += new_lines(old, new, current)
            after = after.replace(old, new, 1) if old else after + new
    deny = os.environ.get("MEMIDX_DENY_LINK_RE")
    if deny:
        pairs = [(current, after)] if tool == "Write" else _edits(tool, tool_input)
        if sum(len(re.findall(deny, new)) - len(re.findall(deny, old)) for old, new in pairs) > 0:
            return "this kind of link does not belong in the index. " + (os.environ.get("MEMIDX_DENY_LINK_HINT") or "")
    long = [ln for ln in added if len(ln) > line_max]
    if long:
        return ("%d new index line(s) longer than %d characters (first: %d). Keep one short line per note - "
                "a link plus a few words - and put the detail in the note file." % (len(long), line_max, len(long[0])))
    size_before, size_after = len(current.encode("utf-8")), len(after.encode("utf-8"))
    if size_after > size_before and size_after > bytes_max:
        return ("the index would grow to %d bytes (cap %d). Lines past the load limit are silently not loaded. "
                "Move older lines into a secondary index note and link it with one line." % (size_after, bytes_max))
    n_before, n_after = len(current.splitlines()), len(after.splitlines())
    if n_after > n_before and n_after > lines_max:
        return ("the index would grow to %d lines (cap %d). Lines past the load limit are silently not loaded. "
                "Move older lines into a secondary index note and link it with one line." % (n_after, lines_max))
    return None


def main() -> int:
    try:
        data = json.load(sys.stdin)
        tool = str(data.get("tool_name") or "")
        if tool not in ("Write", "Edit", "MultiEdit"):
            return 0
        reason = check(tool, data.get("tool_input") or {})
        if reason:
            _log("deny %s" % reason[:200])
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                     "permissionDecisionReason": "memory_index_guard: " + reason}}))
    except Exception as e:  # noqa: BLE001 - a broken guard must never block work
        _log("error %s" % type(e).__name__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
