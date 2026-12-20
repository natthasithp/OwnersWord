#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""dead_dependency_guard.py - Claude Code PreToolUse hook that keeps retired services from coming back.

Failure it prevents: a service, library or command was retired, but old notes, old code and the
model's own memory still know it. An agent writes a new call to the dead endpoint or imports the
removed module. Nothing fails loudly; the message just never arrives, or the job silently does
nothing, until someone notices weeks later.

How it decides: you list what is retired in a JSON file, each entry with what replaces it.

  {"retired": [
    {"host": "api.old-push.example", "instead": "notify.send()"},
    {"import": "legacy_mailer", "instead": "mail.outbox"},
    {"command": "oldctl", "instead": "newctl"},
    {"pattern": "OLD_SERVICE_TOKEN", "instead": "the new service's key", "note": "retired 2026-08"}
  ]}

  host / import / command / pattern  one of these says what to look for (pattern = your own regex)
  instead                            what to use now (shown in the deny reason)
  note                               optional context shown in the reason

Checked: the Bash command, the content of Write, the new text of Edit and MultiEdit, the new
source of NotebookEdit. Comment lines (starting with # or //) are ignored, so a tombstone note
saying "X was retired" can stay. An Edit whose old text already contains the same match passes:
the guard stops new uses, not work around existing ones. Files matching DEAD_DEP_SKIP_PATHS
(docs and the config file itself by default) are not checked.

Environment:
  DEAD_DEP_CONFIG       path to the JSON file (nothing is denied when unset)
  DEAD_DEP_SKIP_PATHS   regex for file paths never checked (default: \\.(md|rst|txt)$)
  DEAD_DEP_LOG          optional log file path (no log when unset)

Fails open: any internal error, a missing or broken config file, or a bad regex means no deny.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sys

COMMENT = re.compile(r"^\s*(?:#|//)")


def _cfg(name: str, default: str) -> str:
    v = os.environ.get(name)
    return default if v is None or v == "" else v


def _log(msg: str) -> None:
    path = os.environ.get("DEAD_DEP_LOG")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            ts = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
            fh.write("%s %s\n" % (ts, msg))
    except OSError:
        sys.stderr.write("dead_dependency_guard: log write failed\n")


def compile_entry(entry: dict) -> tuple | None:
    """Pure: (regex, label) for one config entry, or None when it is unusable."""
    try:
        if entry.get("host"):
            h = str(entry["host"])
            return re.compile(r"(?<![\w.-])%s(?![\w-]|\.\w)" % re.escape(h), re.I), h
        if entry.get("import"):
            m = re.escape(str(entry["import"]))
            return re.compile(r"^\s*(?:from\s+%s(?:\.\w+)*\s+import\b|import\s+(?:[\w.]+\s*,\s*)*%s\b)"
                              r"|\brequire\(\s*['\"]%s['\"]\s*\)|\bimport\s+.*\bfrom\s+['\"]%s['\"]"
                              % (m, m, m, m), re.M), str(entry["import"])
        if entry.get("command"):
            c = re.escape(str(entry["command"]))
            return re.compile(r"(?:^|[;&|(`!]|\$\(|\b(?:sudo|exec|then|do)\s)\s*(?:[\w./-]*/)?%s(?![\w.-])" % c, re.M), str(entry["command"])
        if entry.get("pattern"):
            return re.compile(str(entry["pattern"]), re.M), str(entry["pattern"])
    except re.error:
        _log("bad regex in entry")
    return None


def load_config(path: str | None) -> list:
    """[(regex, label, instead, note)]. Missing, unreadable or malformed = nothing (fail open)."""
    if not path:
        return []
    try:
        with open(path, encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError) as e:
        _log("config unreadable %s" % type(e).__name__)
        return []
    out = []
    for entry in (cfg.get("retired") if isinstance(cfg, dict) else None) or []:
        if not isinstance(entry, dict):
            continue
        got = compile_entry(entry)
        if got:
            out.append((got[0], got[1], str(entry.get("instead") or ""), str(entry.get("note") or "")))
    return out


def _code_only(text: str) -> str:
    return "\n".join(line for line in (text or "").splitlines() if not COMMENT.match(line))


def texts_of(tool: str, ti: dict) -> list:
    """Pure: [(new_text, old_text)] this call would add."""
    if tool == "Bash":
        return [(str(ti.get("command") or ""), "")]
    if tool == "Write":
        return [(str(ti.get("content") or ""), "")]
    if tool == "Edit":
        return [(str(ti.get("new_string") or ""), str(ti.get("old_string") or ""))]
    if tool == "MultiEdit":
        return [(str(e.get("new_string") or ""), str(e.get("old_string") or ""))
                for e in (ti.get("edits") or []) if isinstance(e, dict)]
    if tool == "NotebookEdit":
        return [(str(ti.get("new_source") or ""), "")]
    return []


def check(tool: str, ti: dict, entries: list, config_path: str = "") -> str | None:
    """Pure: the reason to deny this call, or None."""
    if not entries:
        return None
    path = str(ti.get("file_path") or ti.get("notebook_path") or "")
    if path:
        if config_path and os.path.abspath(path) == os.path.abspath(config_path):
            return None
        try:
            if re.search(_cfg("DEAD_DEP_SKIP_PATHS", r"\.(md|rst|txt)$"), path):
                return None
        except re.error:
            _log("bad DEAD_DEP_SKIP_PATHS")
    for new, old in texts_of(tool, ti):
        code, old_code = _code_only(new), _code_only(old)
        for rx, label, instead, note in entries:
            if rx.search(code) and not rx.search(old_code):
                why = "`%s` is retired" % label[:80]
                if note:
                    why += " (%s)" % note[:200]
                if instead:
                    why += "; use %s instead" % instead[:200]
                return why
    return None


def main() -> int:
    try:
        data = json.load(sys.stdin)
        tool = str(data.get("tool_name") or "")
        config_path = os.environ.get("DEAD_DEP_CONFIG") or ""
        why = check(tool, data.get("tool_input") or {}, load_config(config_path), config_path)
        if not why:
            return 0
        _log("deny session=%s tool=%s" % (data.get("session_id", "?"), tool))
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": "dead_dependency_guard: %s. Do not bring it back; if this use is "
                                        "really needed, ask the owner first." % why,
        }}))
    except Exception as e:  # noqa: BLE001 - a broken gate must never block work
        _log("error %s" % type(e).__name__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
