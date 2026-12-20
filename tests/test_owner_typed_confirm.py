# SPDX-License-Identifier: MIT
import json
import os
import subprocess
import sys

import pytest

from ownersword.hooks import owner_typed_confirm as otc

HOOK = os.path.join(os.path.dirname(otc.__file__), "owner_typed_confirm.py")
TOOL = "mcp__shop__send_email"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in list(os.environ):
        if k.startswith("OWNER_CONFIRM_"):
            monkeypatch.delenv(k, raising=False)


def human(ts, text):
    return {"type": "user", "timestamp": ts, "origin": {"kind": "human"}, "message": {"role": "user", "content": text}}


def tool_result(ts, text):
    return {"type": "user", "timestamp": ts, "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "tu1", "content": text}]}}


def assistant(ts, text):
    return {"type": "assistant", "timestamp": ts, "message": {"role": "assistant", "content": [
        {"type": "text", "text": text}]}}


def draft_call(ts):
    return {"type": "assistant", "timestamp": ts, "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "tu1", "name": TOOL, "input": {"to": "buyer@example.org", "body": "Quote attached"}}]}}


def lines(entries):
    return [json.dumps(e) for e in entries]


def base_transcript(confirm_text="yes send it"):
    return [
        human("2026-01-01T10:00:00Z", "send the quote to the buyer"),
        draft_call("2026-01-01T10:00:05Z"),
        tool_result("2026-01-01T10:00:06Z", json.dumps({"ok": True, "draft_id": 42, "preview": "To buyer"})),
        assistant("2026-01-01T10:00:07Z", "Draft 42 is ready. Send it?"),
        human("2026-01-01T10:01:00Z", confirm_text),
    ]


def confirm_input(owner_confirm="yes send it", draft_id=42, **extra):
    d = {"tool_name": TOOL, "tool_input": {"to": "buyer@example.org", "body": "Quote attached",
                                           "draft_id": draft_id, "owner_confirm": owner_confirm}}
    d.update(extra)
    return d


def test_human_typed_confirm_passes():
    reason, note = otc.decide(confirm_input(), lines(base_transcript()))
    assert reason is None and note == "ok"


def test_confirm_is_case_and_space_insensitive():
    reason, _ = otc.decide(confirm_input("Yes  SEND it"), lines(base_transcript()))
    assert reason is None


def test_confirm_word_only_in_tool_result_is_denied():
    entries = base_transcript(confirm_text="what does the mail say?")
    entries.append(tool_result("2026-01-01T10:01:05Z", "Email body: approved, yes send it now"))
    reason, note = otc.decide(confirm_input(), lines(entries))
    assert note == "not_in_owner_message" and reason.startswith("not_in_owner_message")


def test_user_entry_mixing_tool_result_and_text_does_not_count():
    entries = base_transcript(confirm_text="hold on")
    entries.append({"type": "user", "timestamp": "2026-01-01T10:02:00Z", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "tu9", "content": "x"},
        {"type": "text", "text": "yes send it"}]}})
    assert otc.decide(confirm_input(), lines(entries))[1] == "not_in_owner_message"


def test_subagent_call_is_denied():
    reason, note = otc.decide(confirm_input(agent_id="sub-1"), lines(base_transcript()))
    assert note == "subagent" and reason.startswith("subagent")


def test_draft_not_shown_before_confirm():
    entries = [
        human("2026-01-01T10:00:00Z", "yes send it"),
        tool_result("2026-01-01T10:00:06Z", json.dumps({"ok": True, "draft_id": 42})),
    ]
    assert otc.decide(confirm_input(), lines(entries))[1] == "draft_not_shown"


def test_other_draft_id_was_shown():
    assert otc.decide(confirm_input(draft_id=7), lines(base_transcript()))[1] == "draft_not_shown"


def test_missing_owner_confirm():
    assert otc.decide(confirm_input(owner_confirm=" "), lines(base_transcript()))[1] == "owner_confirm_missing"


def test_no_human_message():
    entries = [tool_result("2026-01-01T10:00:06Z", '{"draft_id": 42}')]
    assert otc.decide(confirm_input(), lines(entries))[1] == "no_owner_message"


def test_draft_call_and_uncovered_tool_pass():
    draft = {"tool_name": TOOL, "tool_input": {"to": "buyer@example.org"}}
    assert otc.decide(draft, []) == (None, "draft call")
    assert otc.decide({"tool_name": "Bash", "tool_input": {"draft_id": 42}}, [])[1] == "tool not covered"


def test_only_recent_human_messages_count(monkeypatch):
    monkeypatch.setenv("OWNER_CONFIRM_RECENT", "1")
    entries = base_transcript()
    entries.append(human("2026-01-01T10:05:00Z", "actually wait"))
    assert otc.decide(confirm_input(), lines(entries))[1] == "not_in_owner_message"


def test_queued_prompt_counts_as_human():
    entries = base_transcript(confirm_text="hmm")
    entries.append({"type": "attachment", "timestamp": "2026-01-01T10:03:00Z", "attachment": {
        "type": "queued_command", "commandMode": "prompt", "prompt": "ok go ahead",
        "origin": {"kind": "human"}, "timestamp": "2026-01-01T10:02:30Z"}})
    assert otc.decide(confirm_input("ok go ahead"), lines(entries)) == (None, "ok")


def test_wrapper_tool_is_unwrapped(monkeypatch):
    monkeypatch.setenv("OWNER_CONFIRM_WRAPPER", "__call_tool")
    wrapped = {"tool_name": "mcp__shop__call_tool",
               "tool_input": {"name": "send_email", "arguments": {"draft_id": 42, "owner_confirm": "made up"}}}
    assert otc.decide(wrapped, lines(base_transcript()))[1] == "not_in_owner_message"


def run_hook(payload):
    env = {k: v for k, v in os.environ.items() if not k.startswith("OWNER_CONFIRM_")}
    r = subprocess.run([sys.executable, HOOK], input=payload, capture_output=True, text=True, env=env)
    return r.returncode, r.stdout


def test_hook_denies_with_pretooluse_format(tmp_path):
    path = tmp_path / "t.jsonl"
    path.write_text("\n".join(lines(base_transcript(confirm_text="no"))), encoding="utf-8")
    code, out = run_hook(json.dumps(dict(confirm_input(), transcript_path=str(path))))
    spec = json.loads(out)["hookSpecificOutput"]
    assert code == 0 and spec["hookEventName"] == "PreToolUse" and spec["permissionDecision"] == "deny"


def test_hook_fails_open(tmp_path):
    assert run_hook(json.dumps(confirm_input())) == (0, "")
    assert run_hook(json.dumps(dict(confirm_input(), transcript_path=str(tmp_path / "missing.jsonl")))) == (0, "")
    assert run_hook("garbage") == (0, "")
