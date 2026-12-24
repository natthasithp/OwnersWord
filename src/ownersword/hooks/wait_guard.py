#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""wait_guard.py - Claude Code PreToolUse(Bash) hook that refuses wait loops which can never finish.

Failure it prevents: an agent writes "wait until the job is done" in a shape that never ends, the
session closes, and the loop keeps running (and holding locks) for hours or days.

Denied shapes:
  1. `until/while ... pgrep -f PAT ...; do` where PAT matches the loop's own command line. The shell
     wrapper (`bash -c "..."`) that runs the loop contains PAT, so pgrep always finds it.
     The classic escape `pgrep -f "[d]eploy.sh"` does not match itself and passes.
  2. `ps ... | grep PAT` in a loop condition without `grep -v grep` (same self-match problem).
  3. A loop waiting for a lock file to disappear. Locks taken with flock(1) are never deleted.
  4. A long job (regex WAIT_GUARD_LONG_JOB, default `deploy\\.sh`) wrapped in `timeout N`, run in
     the foreground, or re-run inside a retry loop. Killing it halfway can leave the system broken.

The deny reason teaches the right shape: start the job in the background writing its exit code to
a flag file, then poll for the flag in the foreground.

Environment:
  WAIT_GUARD_LONG_JOB        regex for long-running commands (default: deploy\\.sh)
  WAIT_GUARD_SAFE_ARGS       comma list of args that make a long-job call harmless (default: --help,--check,--dry-run)
  WAIT_GUARD_FOREGROUND      "0" = allow a long job in the foreground (default "1" = deny)
  WAIT_GUARD_LOCK_RE         regex for lock-file paths (default: \\.lock\\b)
  WAIT_GUARD_LOG             optional log file path (no log when unset)

Fails open: any internal error means exit 0 with no output.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sys

LOOP_COND = re.compile(r"\b(?:until|while)\b(.*?)(?:;|\n)\s*do\b", re.S)
LOOP_BODY = re.compile(r"\b(?:for|while|until)\b[^\n]*?(?:;|\n)\s*do\b(.*?)\bdone\b", re.S)
_ARG = r"(?:\"([^\"]+)\"|'([^']+)'|([^\s;|&)]+))"
PGREP = re.compile(r"\bpgrep\s+((?:-[A-Za-z]+\s+)*)" + _ARG)
PS_GREP = re.compile(r"\bps\b[^|;&]*\|\s*grep\s+((?:-[A-Za-z]+\s+)*)" + _ARG)
# heredoc bodies and quoted strings: text that *describes* a loop must not be judged as one
QUOTED = re.compile(r"<<-?\s*['\"]?(\w+)['\"]?.*?\n\1\b|\"(?:[^\"\\]|\\.)*\"|'[^']*'", re.S)
TIMEOUT_PREFIX = r"timeout\s+(?:-{1,2}[\w-]+(?:[ =]\S+)?\s+)*\d[\w.]*\s+(?:(?:bash|sh)\s+)?"

FIX = ("Right way: start the job in the background and write its exit code to a flag file "
       "(Bash run_in_background, or `nohup setsid bash -c '<job>; echo $? > /tmp/<name>.done' &`), then wait in "
       "the foreground with `until [ -f /tmp/<name>.done ]; do sleep 15; done; cat /tmp/<name>.done` "
       "(still running when the tool timeout nears = poll again), and report the final result in the same turn.")


def _cfg(name: str, default: str) -> str:
    v = os.environ.get(name)
    return default if v is None or v == "" else v


def _log(msg: str) -> None:
    path = os.environ.get("WAIT_GUARD_LOG")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            ts = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
            fh.write("%s %s\n" % (ts, msg))
    except OSError:
        sys.stderr.write("wait_guard: log write failed\n")


def _self_match(pat: str, cmd: str) -> bool:
    """Does `pat` (as pgrep/grep would read it) match the whole command line?"""
    try:
        return re.search(pat, cmd) is not None
    except re.error:
        return pat in cmd


def _long_job_re(long_job: str) -> re.Pattern:
    """An *invocation* of the long job (start of a statement or after bash/sh/exec/then/do/else)."""
    return re.compile(
        r"(?:(?<![\w.])(?:bash|sh|exec|then|do|else)\s+|^\s*|[;&|(!]\s*)(?:%s)?[\w./-]*(?:%s)" % (TIMEOUT_PREFIX, long_job),
        re.M,
    )


def _check_long_job(plain: str, background: bool | None) -> str | None:
    job = _long_job_re(_cfg("WAIT_GUARD_LONG_JOB", r"deploy\.sh"))
    safe = [a.strip() for a in _cfg("WAIT_GUARD_SAFE_ARGS", "--help,--check,--dry-run").split(",") if a.strip()]
    for m in job.finditer(plain):
        rest = re.split(r"[;\n|&]", plain[m.end():], maxsplit=1)[0]
        if any(a in rest.split() for a in safe):
            continue
        if re.search(r"\btimeout\s", m.group(0)):
            return ("a long job wrapped in `timeout`: when the timeout fires halfway the job is killed mid-step and "
                    "can leave the system half-changed")
        if background is False and _cfg("WAIT_GUARD_FOREGROUND", "1") != "0":
            return ("a long job run in the foreground: the Bash tool has its own time limit and will kill it "
                    "halfway")
    for body in [b.group(1) for b in LOOP_BODY.finditer(plain)] + [c.group(1) for c in LOOP_COND.finditer(plain)]:
        if job.search(body):
            return ("a loop that re-runs a long job until it succeeds: parallel sessions collide on its lock and a "
                    "real failure makes the loop run it again and again; queue or run it once instead")
    return None


def check(cmd: str, background: bool | None = None) -> str | None:
    """Pure: the reason to deny `cmd`, or None. `background` = the call's run_in_background (None = unknown)."""
    plain = QUOTED.sub(" ", cmd or "")
    why = _check_long_job(plain, background)
    if why:
        return why
    conds = [m.group(1) for m in LOOP_COND.finditer(cmd or "")]
    if not conds:
        return None
    cond = "\n".join(conds)
    for m in PGREP.finditer(cond):
        pat = m.group(2) or m.group(3) or m.group(4)
        if "f" in m.group(1) and _self_match(pat, cmd):
            return ("a wait loop on `pgrep -f %s` finds its own command line every round, so it never ends "
                    "(use a pattern like `[x]yz` that cannot match itself, or better, a flag file)" % pat[:60])
    if not re.search(r"grep\s+-v\s+grep", cond):
        for m in PS_GREP.finditer(cond):
            pat = m.group(2) or m.group(3) or m.group(4)
            if _self_match(pat, cmd):
                return "a wait loop on `ps | grep %s` matches its own command line every round, so it never ends" % pat[:60]
    lock = _cfg("WAIT_GUARD_LOCK_RE", r"\.lock\b")
    if re.search(r"(?:\[\[?|\btest)\s*!?\s*-[ef]\s+[\"']?[^\s\"'\]]*(?:%s)" % lock, cond):
        return ("a loop waiting for a lock file to disappear: lock files held with flock are never deleted, so it "
                "never ends")
    return None


def main() -> int:
    try:
        data = json.load(sys.stdin)
        ti = data.get("tool_input") or {}
        cmd = str(ti.get("command") or "")
        bg = ti.get("run_in_background")
        why = check(cmd, background=bool(bg) if bg is not None else False)
        if not why:
            return 0
        _log("deny session=%s cmd=%s" % (data.get("session_id", "?"), cmd[:300].replace("\n", " ")))
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": "wait_guard: %s. %s" % (why, FIX),
        }}))
    except Exception as e:  # noqa: BLE001 - a broken gate must never block work
        _log("error %s" % type(e).__name__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
