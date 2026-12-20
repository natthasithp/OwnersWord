#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""done_needs_proof.py - Claude Code Stop hook: no "done" or "tests pass" claim without a check in the turn.

Failure it prevents: the agent edits code and ends with "Fixed, all tests pass" when no test,
build or request was run in that turn. The owner trusts the sentence, and the bug ships.

How it decides, for the turn that is ending (everything after the last prompt a person typed):
  1. The final message claims success (done, fixed, works, tests pass, green, verified, ...),
     and the claim is not negated ("not done yet") or openly qualified ("not tested").
  2. The turn changed something (Edit, Write, MultiEdit or NotebookEdit), unless
     DONE_PROOF_REQUIRE_CHANGE=0.
  3. No tool call in the turn counts as a check: no Bash command matching DONE_PROOF_CHECK_RE
     (tests, builds, linters, type checks, HTTP requests), and no tool named in DONE_PROOF_CHECK_TOOLS.
All three = block once, telling the agent to run a check or say plainly that it did not.

It never loops. When Claude Code is already continuing because of a stop hook (stop_hook_active),
it allows. Sessions with no prompt typed by a person (scripted `claude -p` runs, subagents) are
skipped, because nobody reads the claim there. Message text is never written to the log.

Environment:
  DONE_PROOF_CHECK_RE        regex for Bash commands that count as a check (default: common test,
                             build, lint and HTTP commands)
  DONE_PROOF_CHECK_TOOLS     comma list of tool names that count as a check (e.g. Agent)
  DONE_PROOF_CLAIM_RE        regex for a success claim (default: English done/fixed/passing words)
  DONE_PROOF_REQUIRE_CHANGE  "0" = also judge turns that changed no file (default "1")
  DONE_PROOF_LOG             optional log file path (no log when unset)

Fails open: any internal error means exit 0 with no output.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sys

TAIL_BYTES = 8 * 1024 * 1024
CHANGE_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")

CHECK_RE = (r"\b(?:pytest|py\.test|unittest|tox|nox|(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?(?:test|build|lint|check)|"
            r"go\s+(?:test|vet|build)|cargo\s+(?:test|check|build|clippy)|make(?:\s+-\S+)*\s+(?:test|check|build)|"
            r"mvn\s+\S*(?:test|verify)|gradlew?\s+\S*(?:test|check|build)|dotnet\s+(?:test|build)|ctest|"
            r"jest|vitest|mocha|rspec|phpunit|playwright|cypress|bats|ruff|flake8|pylint|mypy|pyright|eslint|"
            r"tsc|shellcheck|curl|wget|httpie|http\s+(?:GET|POST)|docker\s+compose\s+config|terraform\s+(?:plan|validate))\b")
CLAIM_RE = (r"\b(?:done|finished|completed?|fixed|resolved|works(?:\s+now)?|working\s+now|"
            r"(?:all\s+)?tests?\s+(?:now\s+)?(?:pass(?:es|ed|ing)?|green)|passing|passed|green|verified|"
            r"ready\s+to\s+(?:merge|ship|deploy))\b")
NEGATION = re.compile(r"\b(?:not|n't|never|no|isn't|aren't|wasn't|haven't|hasn't|yet\s+to)\W+(?:\w+\W+){0,2}$", re.I)
HONEST = re.compile(r"\b(?:untested|not\s+(?:yet\s+)?(?:tested|verified|run|checked)|did\s*n[o']t\s+(?:run|test|verify|check)|"
                    r"could\s*n[o']t\s+(?:run|test|verify)|unverified|without\s+(?:running|testing))\b", re.I)

REASON = ("Your final message claims the work is done or passing, but nothing in this turn checked it "
          "(no test, build, lint or request was run after the edits). Run the check now and report its "
          "real result, or say plainly that the change is not verified yet and what still needs checking.")


def _cfg(name: str, default: str) -> str:
    v = os.environ.get(name)
    return default if v is None or v == "" else v


def _log(msg: str) -> None:
    path = os.environ.get("DONE_PROOF_LOG")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            ts = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
            fh.write("%s %s\n" % (ts, msg))
    except OSError:
        sys.stderr.write("done_needs_proof: log write failed\n")


def _blocks(entry: dict) -> list:
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return content if isinstance(content, list) else []


def is_human_prompt(entry: dict) -> bool:
    """A prompt a person typed: a main-thread user line with text, not a tool result or injected meta text.
    Where Claude Code records an origin, it must say human."""
    if entry.get("type") != "user" or entry.get("isMeta") or entry.get("isSidechain"):
        return False
    origin = entry.get("origin")
    if isinstance(origin, dict) and origin.get("kind") != "human":
        return False
    blocks = _blocks(entry)
    if any(b.get("type") == "tool_result" for b in blocks if isinstance(b, dict)):
        return False
    return any(b.get("type") == "text" and str(b.get("text") or "").strip() for b in blocks if isinstance(b, dict))


def turn_facts(lines: list) -> dict:
    """Pure: tool calls made since the last human prompt, plus the turn's last assistant text."""
    entries = []
    for line in lines:
        try:
            e = json.loads(line) if isinstance(line, str) else line
        except ValueError:
            continue
        if isinstance(e, dict):
            entries.append(e)
    start = None
    for i in range(len(entries) - 1, -1, -1):
        if is_human_prompt(entries[i]):
            start = i
            break
    facts = {"human": start is not None, "changed": False, "commands": [], "tools": [], "last_text": ""}
    if start is None:
        return facts
    for e in entries[start + 1:]:
        if e.get("type") != "assistant" or e.get("isSidechain"):
            continue
        texts = []
        for b in _blocks(e):
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use":
                name = str(b.get("name") or "")
                facts["tools"].append(name)
                if name in CHANGE_TOOLS:
                    facts["changed"] = True
                if name == "Bash":
                    facts["commands"].append(str((b.get("input") or {}).get("command") or ""))
            elif b.get("type") == "text" and str(b.get("text") or "").strip():
                texts.append(str(b["text"]))
        if texts:
            facts["last_text"] = "\n".join(texts)
    return facts


def claims_done(text: str) -> bool:
    """Pure: does the message claim success, without negating or openly qualifying it?"""
    if not text or HONEST.search(text):
        return False
    try:
        claim = re.compile(_cfg("DONE_PROOF_CLAIM_RE", CLAIM_RE), re.I)
    except re.error:
        claim = re.compile(CLAIM_RE, re.I)
    for m in claim.finditer(text):
        before = text[max(0, m.start() - 40):m.start()]
        if not NEGATION.search(before):
            return True
    return False


def has_check(facts: dict) -> bool:
    try:
        check = re.compile(_cfg("DONE_PROOF_CHECK_RE", CHECK_RE), re.I)
    except re.error:
        check = re.compile(CHECK_RE, re.I)
    if any(check.search(c) for c in facts.get("commands", [])):
        return True
    named = {t.strip() for t in _cfg("DONE_PROOF_CHECK_TOOLS", "").split(",") if t.strip()}
    return bool(named.intersection(facts.get("tools", [])))


def decide(facts: dict, last_message: str, stop_hook_active: bool = False) -> str | None:
    """Pure: the reason to block the stop, or None to let the turn end."""
    if stop_hook_active or not facts.get("human"):
        return None
    if _cfg("DONE_PROOF_REQUIRE_CHANGE", "1") != "0" and not facts.get("changed"):
        return None
    if not claims_done(last_message or facts.get("last_text", "")):
        return None
    if has_check(facts):
        return None
    return REASON


def _read_tail(path: str) -> list:
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            fh.seek(max(0, size - TAIL_BYTES))
            return fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []


def main() -> int:
    try:
        data = json.load(sys.stdin)
        if data.get("stop_hook_active"):
            return 0
        facts = turn_facts(_read_tail(str(data.get("transcript_path") or "")))
        why = decide(facts, str(data.get("last_assistant_message") or ""), False)
        if not why:
            return 0
        _log("block session=%s commands=%d" % (data.get("session_id", "?"), len(facts["commands"])))
        print(json.dumps({"decision": "block", "reason": "done_needs_proof: %s" % why}))
    except Exception as e:  # noqa: BLE001 - a broken hook must never trap a session
        _log("error %s" % type(e).__name__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
