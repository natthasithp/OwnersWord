#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""compact_carry.py - carry hard facts of a Claude Code session across context compaction.

Failure it prevents: when a long session is compacted, the model-written summary tends to drop the
human's exact instructions, which files were already edited and which commits were already made.
After compaction the agent redoes work, asks again, or forgets it already committed.

Two hook modes, no LLM involved (everything is read straight from the transcript):
  --save    PreCompact hook: read the transcript JSONL and write a short markdown note per session.
  --inject  SessionStart hook (matcher "compact"): print that note as additionalContext.

Collected facts:
  * prompts the human typed (type "user", origin.kind "human"; never tool results, isMeta or sidechain)
  * files written or edited (Write / Edit / MultiEdit / NotebookEdit)
  * commit hashes seen in the output of `git commit` commands
  * optional references found in the human's prompts (COMPACT_CARRY_REF_RE, e.g. issue keys)

Environment:
  COMPACT_CARRY_DIR        note folder (default ~/.claude/compact-carry, created mode 700, notes mode 600)
  COMPACT_CARRY_KEEP_DAYS  notes older than this are deleted on save (default 14)
  COMPACT_CARRY_REF_RE     optional regex; group 1 (or the whole match) is listed as a reference
  COMPACT_CARRY_REF_TOOLS  optional "tool:argument" list (comma separated); that argument of a matching tool call
                           (last part of an MCP name counts) is listed as a reference too
  COMPACT_CARRY_COUNT_RE   optional regex; Bash commands that match (heredocs excluded) are counted in the note
  COMPACT_CARRY_COUNT_LABEL  label of that count (default "matching commands run")
  COMPACT_CARRY_PROMPT_CHARS  longest part of one human message that is kept (default 400). With a higher value the
                           newest messages get the free room first; the note as a whole stays within MAX_CHARS
  COMPACT_CARRY_LOG        optional log file path (counts only, never prompt text)

Fails open: any internal error means exit 0 with no output, so compaction is never blocked.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sys
import time

MAX_PROMPTS = 15
PROMPT_CHARS = 400
MAX_FILES = 40
MAX_REFS = 20
MAX_CHARS = 9000
EDIT_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")
SID_RE = re.compile(r"^[A-Za-z0-9_-]{8,80}$")
COMMIT_RE = re.compile(r"\bgit\s+(?:-C\s+\S+\s+)?(?:-c\s+\S+\s+)*commit\b")
# "[main 0f0eb77] message" from git commit, or a bare hash line (git log -1 --format=%h)
HASH_RE = re.compile(r"^\[[^\]\n]*?\b([0-9a-f]{7,12})\]|^([0-9a-f]{7,40})\s*$", re.M)


def carry_dir() -> str:
    return os.environ.get("COMPACT_CARRY_DIR") or os.path.expanduser("~/.claude/compact-carry")


def prompt_chars() -> int:
    try:
        n = int(os.environ.get("COMPACT_CARRY_PROMPT_CHARS") or PROMPT_CHARS)
    except ValueError:
        return PROMPT_CHARS
    return n if n > 0 else PROMPT_CHARS


def _prompt_lines(prompts: list, room: int) -> list:
    """Every message keeps its first PROMPT_CHARS; what is left of `room` goes to the newest ones, up to the option."""
    limit = prompt_chars()
    ps = [" ".join(p.split()) for p in prompts]
    keep = [min(len(p), PROMPT_CHARS, limit) for p in ps]
    spare = room - sum(k + len("\n  >  ...") for k in keep)
    for i in range(len(ps) - 1, -1, -1):
        extra = min(min(len(ps[i]), limit) - keep[i], max(spare, 0))
        keep[i] += extra
        spare -= extra
    return ["  > " + (p[:k] + " ..." if len(p) > k else p) for p, k in zip(ps, keep)]


def _log(msg: str) -> None:
    path = os.environ.get("COMPACT_CARRY_LOG")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            ts = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
            fh.write("%s %s\n" % (ts, msg))
    except OSError:
        sys.stderr.write("compact_carry: log write failed\n")


def human_text(entry: dict) -> str:
    """Pure: the text a human typed in this transcript entry, or "" for anything else."""
    if entry.get("type") != "user" or entry.get("isMeta") or entry.get("isSidechain"):
        return ""
    if (entry.get("origin") or {}).get("kind") != "human":
        return ""
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
        return ""
    return "\n".join(str(b.get("text") or "") for b in content
                     if isinstance(b, dict) and b.get("type") == "text").strip()


def _result_text(block: dict) -> str:
    r = block.get("content")
    if isinstance(r, list):
        return " ".join(str(x.get("text") or "") for x in r if isinstance(x, dict))
    return str(r or "")


def _ref_re() -> re.Pattern | None:
    pat = os.environ.get("COMPACT_CARRY_REF_RE")
    if not pat:
        return None
    try:
        return re.compile(pat)
    except re.error:
        _log("bad COMPACT_CARRY_REF_RE")
        return None


def _ref_tools() -> dict:
    """{tool name: argument name} from COMPACT_CARRY_REF_TOOLS"""
    pairs = [p.strip().split(":", 1) for p in (os.environ.get("COMPACT_CARRY_REF_TOOLS") or "").split(",") if ":" in p]
    return {t.strip(): a.strip() for t, a in pairs}


def _count_re() -> re.Pattern | None:
    pat = os.environ.get("COMPACT_CARRY_COUNT_RE")
    if not pat:
        return None
    try:
        return re.compile(pat)
    except re.error:
        _log("bad COMPACT_CARRY_COUNT_RE")
        return None


def facts(entries, ref_re: re.Pattern | None = None) -> dict:
    """Transcript entries (dicts) -> {prompts, files, commits, refs} (+ count when COMPACT_CARRY_COUNT_RE is set)."""
    ref_tools, count_re, count = _ref_tools(), _count_re(), 0
    prompts: list[str] = []
    files: list[str] = []
    commits: list[str] = []
    refs: list[str] = []
    pending: dict = {}
    for d in entries:
        if not isinstance(d, dict):
            continue
        t = human_text(d)
        if t:
            prompts.append(t)
            if ref_re is not None:
                for m in ref_re.finditer(t):
                    r = m.group(1) if m.groups() else m.group(0)
                    if r and r not in refs:
                        refs.append(r)
            continue
        if d.get("isSidechain"):
            continue
        content = (d.get("message") or {}).get("content")
        if not isinstance(content, list):
            continue
        for c in content:
            if not isinstance(c, dict):
                continue
            if c.get("type") == "tool_use":
                name, inp = str(c.get("name") or ""), c.get("input") or {}
                path = inp.get("file_path") or inp.get("notebook_path")
                if name in EDIT_TOOLS and path:
                    p = str(path)
                    if p in files:
                        files.remove(p)
                    files.append(p)
                elif name == "Bash":
                    cmd = str(inp.get("command") or "")
                    if COMMIT_RE.search(cmd):
                        pending[c.get("id")] = (cmd, "<<" in cmd)
                    if count_re is not None and "<<" not in cmd and count_re.search(cmd):
                        count += 1
                elif name.rsplit("__", 1)[-1] in ref_tools:
                    ref = str(inp.get(ref_tools[name.rsplit("__", 1)[-1]]) or "")
                    if ref and ref not in refs:
                        refs.append(ref)
            elif c.get("type") == "tool_result" and c.get("tool_use_id") in pending:
                cmd, heredoc = pending.pop(c.get("tool_use_id"))
                hashes = [] if c.get("is_error") else [a or b for a, b in HASH_RE.findall(_result_text(c))]
                if heredoc and not hashes:
                    continue  # a heredoc that merely *contains* "git commit" text
                m = re.search(r"-C\s+(\S+)", cmd)
                repo = (" @ " + m.group(1)) if m else ""
                commits.append((hashes[-1] if hashes else "(no hash seen, check git log)") + repo)
    out = {"prompts": prompts, "files": files, "commits": commits, "refs": refs}
    if count_re is not None:
        out["count"] = count
    return out


def render(f: dict) -> str:
    """Pure: facts -> markdown note (at most MAX_CHARS)."""
    out = ["## Pre-compaction record (read straight from the transcript, not a model summary)",
           "Use it together with the compaction summary. If they disagree, trust this list, then check the real "
           "state (git log, the files) before going on."]
    if f.get("refs"):
        out.append("- references mentioned: " + ", ".join(f["refs"][:MAX_REFS]))
    if f.get("commits"):
        out.append("- commits made (%d): %s" % (len(f["commits"]), ", ".join(f["commits"][-20:])))
    if "count" in f:
        out.append("- %s: %d" % (os.environ.get("COMPACT_CARRY_COUNT_LABEL") or "matching commands run", f["count"]))
    if f.get("files"):
        out.append("- files edited or written (%d, newest last):" % len(f["files"]))
        out += ["  - " + p for p in f["files"][-MAX_FILES:]]
    ps = f.get("prompts") or []
    shown = ps[-MAX_PROMPTS:]
    if shown:
        out.append("- human messages verbatim (last %d of %d, oldest first):" % (len(shown), len(ps)))
        out += _prompt_lines(shown, MAX_CHARS - len("\n".join(out)))
    s = "\n".join(out)
    if len(s) > MAX_CHARS:
        s = s[:MAX_CHARS] + "\n(cut at %d characters)" % MAX_CHARS
    return s


def read_transcript(path: str) -> list:
    rows = []
    with open(path, encoding="utf-8", errors="ignore") as fh:
        for ln in fh:
            if '"type"' not in ln:
                continue
            try:
                rows.append(json.loads(ln))
            except ValueError as e:                    # a torn last line while the session is still writing
                _log("line skipped %s" % type(e).__name__)
                continue
    return rows


def note_path(session_id: str) -> str:
    if not SID_RE.match(session_id or ""):
        raise ValueError("unexpected session_id format")
    return os.path.join(carry_dir(), session_id + ".md")


def prune(now: float | None = None) -> int:
    keep = int(os.environ.get("COMPACT_CARRY_KEEP_DAYS") or 14)
    cut = (now or time.time()) - keep * 86400
    n = 0
    d = carry_dir()
    for fn in os.listdir(d):
        p = os.path.join(d, fn)
        if fn.endswith(".md") and os.path.getmtime(p) < cut:
            os.remove(p)
            n += 1
    return n


def save(data: dict) -> str:
    path = note_path(str(data.get("session_id") or ""))
    os.makedirs(carry_dir(), mode=0o700, exist_ok=True)
    f = facts(read_transcript(str(data.get("transcript_path") or "")), _ref_re())
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(render(f))
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    _log("save prompts=%d files=%d commits=%d pruned=%d"
         % (len(f["prompts"]), len(f["files"]), len(f["commits"]), prune()))
    return path


def inject(data: dict) -> str:
    """JSON for SessionStart, or "" when there is nothing to add."""
    if str(data.get("source") or "compact") != "compact":
        return ""
    path = note_path(str(data.get("session_id") or ""))
    if not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8") as fh:
        note = fh.read()
    return json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": note}})


def main(argv: list[str]) -> int:
    mode = argv[1] if len(argv) > 1 else ""
    try:
        data = json.load(sys.stdin)
        if mode == "--save":
            save(data)
        elif mode == "--inject":
            out = inject(data)
            if out:
                print(out)
        else:
            _log("unknown mode")
    except Exception as e:  # noqa: BLE001 - never block compaction
        _log("error %s %s" % (mode, type(e).__name__))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
