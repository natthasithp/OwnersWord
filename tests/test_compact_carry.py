# SPDX-License-Identifier: MIT
import json
import os
import re
import stat
import subprocess
import sys
import time

import pytest

from ownersword.hooks import compact_carry as cc

HOOK = os.path.join(os.path.dirname(cc.__file__), "compact_carry.py")
SID = "session-abc12345"


def human(text):
    return {"type": "user", "origin": {"kind": "human"}, "message": {"role": "user", "content": text}}


def transcript():
    return [
        human("Please fix the login timeout, see REF-42"),
        {"type": "user", "isMeta": True, "origin": {"kind": "human"}, "message": {"content": "meta text"}},
        {"type": "user", "origin": {"kind": "human"}, "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t0", "content": "tool output that looks like a prompt"}]}},
        {"type": "user", "isSidechain": True, "origin": {"kind": "human"}, "message": {"content": "subagent prompt"}},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "Edit", "input": {"file_path": "/src/app/login.py"}},
            {"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "git commit -m 'fix login'"}},
        ]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t2", "content": "[main 1a2b3c4d] fix login\n 1 file changed"}]}},
        human("now deploy it"),
    ]


def test_facts():
    f = cc.facts(transcript(), re.compile(r"\b(REF-\d+)\b"))
    assert f["prompts"] == ["Please fix the login timeout, see REF-42", "now deploy it"]
    assert f["files"] == ["/src/app/login.py"]
    assert f["commits"] == ["1a2b3c4d"]
    assert f["refs"] == ["REF-42"]


def test_heredoc_mentioning_commit_is_not_a_commit():
    entries = [
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "h1", "name": "Bash",
             "input": {"command": "cat > notes.txt <<'EOF'\nthen git commit the change\nEOF"}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "h1", "content": ""}]}},
    ]
    assert cc.facts(entries)["commits"] == []


def test_note_path_rejects_bad_session_id(tmp_path, monkeypatch):
    monkeypatch.setenv("COMPACT_CARRY_DIR", str(tmp_path))
    with pytest.raises(ValueError):
        cc.note_path("../../etc/passwd")


def test_save_inject_round_trip(tmp_path, monkeypatch):
    carry = tmp_path / "carry"
    monkeypatch.setenv("COMPACT_CARRY_DIR", str(carry))
    tpath = tmp_path / "t.jsonl"
    tpath.write_text("\n".join(json.dumps(e) for e in transcript()) + "\n{torn line", encoding="utf-8")
    path = cc.save({"session_id": SID, "transcript_path": str(tpath)})
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    out = json.loads(cc.inject({"session_id": SID, "source": "compact"}))
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert out["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert "now deploy it" in ctx and "/src/app/login.py" in ctx and "1a2b3c4d" in ctx
    assert "tool output that looks like a prompt" not in ctx and "subagent prompt" not in ctx
    assert cc.inject({"session_id": SID, "source": "startup"}) == ""
    assert cc.inject({"session_id": "other-session-1", "source": "compact"}) == ""


def test_round_trip_through_the_hook_process(tmp_path):
    tpath = tmp_path / "t.jsonl"
    tpath.write_text("\n".join(json.dumps(e) for e in transcript()), encoding="utf-8")
    env = dict(os.environ, COMPACT_CARRY_DIR=str(tmp_path / "carry"))
    payload = json.dumps({"session_id": SID, "transcript_path": str(tpath)})
    r = subprocess.run([sys.executable, HOOK, "--save"], input=payload, capture_output=True, text=True, env=env)
    assert (r.returncode, r.stdout) == (0, "")
    payload = json.dumps({"session_id": SID, "source": "compact"})
    r = subprocess.run([sys.executable, HOOK, "--inject"], input=payload, capture_output=True, text=True, env=env)
    assert r.returncode == 0
    assert "now deploy it" in json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]
    r = subprocess.run([sys.executable, HOOK, "--save"], input="nope", capture_output=True, text=True, env=env)
    assert (r.returncode, r.stdout) == (0, "")


def test_prune(tmp_path, monkeypatch):
    monkeypatch.setenv("COMPACT_CARRY_DIR", str(tmp_path))
    monkeypatch.delenv("COMPACT_CARRY_KEEP_DAYS", raising=False)
    old = tmp_path / "old-session-1.md"
    old.write_text("x", encoding="utf-8")
    past = time.time() - 30 * 86400
    os.utime(old, (past, past))
    (tmp_path / "new-session-1.md").write_text("y", encoding="utf-8")
    assert cc.prune() == 1
    assert sorted(os.listdir(tmp_path)) == ["new-session-1.md"]


# ── COMPACT_CARRY_PROMPT_CHARS: a long brief keeps its limits ──
def _facts(prompts):
    return {"prompts": prompts, "files": [], "commits": [], "refs": []}


def test_long_message_is_cut_at_400_by_default():
    note = cc.render(_facts(["x" * 390 + " LIMIT-AT-THE-END " + "y" * 900]))
    assert "x" * 390 in note and "LIMIT-AT-THE-END" not in note


def test_prompt_chars_option_keeps_a_long_message(monkeypatch):
    monkeypatch.setenv("COMPACT_CARRY_PROMPT_CHARS", "3000")
    assert "LIMIT-AT-THE-END" in cc.render(_facts(["x" * 2500 + " LIMIT-AT-THE-END"]))


def test_long_older_messages_never_push_out_the_newest(monkeypatch):
    monkeypatch.setenv("COMPACT_CARRY_PROMPT_CHARS", "8000")
    note = cc.render(_facts(["old%d " % i + "x" * 7000 for i in range(14)] + ["NEWEST " + "z" * 2000 + " END"]))
    assert " END" in note and len(note) <= cc.MAX_CHARS
    assert all("old%d " % i in note for i in range(14))


@pytest.mark.parametrize("bad", ["", "abc", "-5", "0"])
def test_bad_prompt_chars_falls_back_to_400(monkeypatch, bad):
    monkeypatch.setenv("COMPACT_CARRY_PROMPT_CHARS", bad)
    note = cc.render(_facts(["x" * 1000]))
    assert "x" * 400 + " ..." in note and "x" * 401 not in note
