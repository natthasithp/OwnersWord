#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""tool_first.py - Claude Code PreToolUse(Bash|Write) hook: use the installed tool before writing ad-hoc code.

Failure it prevents: a proper tool for the job is already installed (an image editor's CLI, a PDF
tool, a document converter, a project helper), but the agent writes a fresh one-off script that
re-implements part of it, badly. The output looks worse, nobody can maintain the script, and the
next session writes yet another one.

How it decides: you list routes in a JSON file. Each route has a regex for the ad-hoc shape and the
tool to use instead. A Bash command, or the content of a script written with Write, that matches a
route is denied, and the reason names the tool. Nothing is denied until you write routes.

  [
    {"pattern": "from PIL import .*ImageDraw", "use": "your image tool's CLI",
     "why": "text on images", "unless": "my_image_cli"},
    {"pattern": "\\\\bsoffice\\\\b.*--convert-to", "use": "scripts/convert.py", "tools": ["Bash"]}
  ]

  pattern  regex searched in the command or written content (required)
  use      the tool to use instead, shown in the deny reason (required)
  why      optional label for the job, shown in the reason
  unless   optional regex; a match means the code already drives the tool, so it passes
  tools    optional list of tool names the route applies to (default: Bash and Write)

Escape hatch: a line `tool-first: <reason>` in the command or file (marker configurable) passes,
because sometimes the tool truly cannot do the job. Write down why, so the next reader knows.

Environment:
  TOOL_FIRST_RULES       path to the JSON route file (nothing is denied when unset)
  TOOL_FIRST_MARKER      bypass marker (default "tool-first:"; needs a reason after it)
  TOOL_FIRST_WRITE_EXT   comma list of script extensions checked on Write (default .py,.sh,.js,.ts,.rb,.pl)
  TOOL_FIRST_LOG         optional log file path (no log when unset)

Fails open: any internal error, a missing or broken route file, or a bad regex means no deny.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sys

DEFAULT_TOOLS = ("Bash", "Write")


def _cfg(name: str, default: str) -> str:
    v = os.environ.get(name)
    return default if v is None or v == "" else v


def _log(msg: str) -> None:
    path = os.environ.get("TOOL_FIRST_LOG")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            ts = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
            fh.write("%s %s\n" % (ts, msg))
    except OSError:
        sys.stderr.write("tool_first: log write failed\n")


def load_rules(path: str | None) -> list:
    """Read the route file. Missing, unreadable or malformed = no routes (fail open)."""
    if not path:
        return []
    try:
        with open(path, encoding="utf-8") as fh:
            rules = json.load(fh)
    except (OSError, ValueError) as e:
        _log("rules unreadable %s" % type(e).__name__)
        return []
    if not isinstance(rules, list):
        return []
    return [r for r in rules if isinstance(r, dict) and r.get("pattern") and r.get("use")]


def _search(pattern: str, text: str) -> bool:
    try:
        return re.search(pattern, text, re.S) is not None
    except re.error:
        _log("bad regex %s" % pattern[:80])
        return False


def bypassed(text: str, marker: str) -> bool:
    """A marker followed by a real reason (at least 3 non-space characters) on the same line."""
    return re.search(re.escape(marker) + r"[ \t]*\S.{2,}", text) is not None


def check(tool: str, tool_input: dict, rules: list) -> str | None:
    """Pure: the reason to deny this call, or None."""
    if tool == "Bash":
        text = str(tool_input.get("command") or "")
    elif tool == "Write":
        path = str(tool_input.get("file_path") or "")
        exts = tuple(e.strip() for e in _cfg("TOOL_FIRST_WRITE_EXT", ".py,.sh,.js,.ts,.rb,.pl").split(",") if e.strip())
        if not path.endswith(exts):
            return None
        text = str(tool_input.get("content") or "")
    else:
        return None
    if not text or bypassed(text, _cfg("TOOL_FIRST_MARKER", "tool-first:")):
        return None
    for r in rules:
        if tool not in (r.get("tools") or DEFAULT_TOOLS):
            continue
        if not _search(r["pattern"], text):
            continue
        if r.get("unless") and _search(r["unless"], text):
            continue
        job = (" for %s" % r["why"]) if r.get("why") else ""
        return ("this is ad-hoc code%s, and an installed tool already does it: use %s. If that tool truly "
                "cannot do this job, add a line `%s <what you tried and why it fails>` and run it again"
                % (job, r["use"], _cfg("TOOL_FIRST_MARKER", "tool-first:")))
    return None


def main() -> int:
    try:
        data = json.load(sys.stdin)
        tool = str(data.get("tool_name") or "")
        why = check(tool, data.get("tool_input") or {}, load_rules(os.environ.get("TOOL_FIRST_RULES")))
        if not why:
            return 0
        _log("deny session=%s tool=%s" % (data.get("session_id", "?"), tool))
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": "tool_first: %s." % why,
        }}))
    except Exception as e:  # noqa: BLE001 - a broken gate must never block work
        _log("error %s" % type(e).__name__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
