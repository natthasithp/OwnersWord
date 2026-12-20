# SPDX-License-Identifier: MIT
import json
import os
import subprocess
import sys

import pytest

from ownersword.hooks import done_needs_proof as dnp

HOOK = os.path.join(os.path.dirname(dnp.__file__), "done_needs_proof.py")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ("DONE_PROOF_CHECK_RE", "DONE_PROOF_CHECK_TOOLS", "DONE_PROOF_CLAIM_RE",
              "DONE_PROOF_REQUIRE_CHANGE", "DONE_PROOF_LOG"):
        monkeypatch.delenv(k, raising=False)


def human(text="please fix the bug"):
    return {"type": "user", "origin": {"kind": "human"}, "message": {"role": "user", "content": text}}


def tool_result():
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "x", "content": "ok"}]}}


def call(name, **inp):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": name, "input": inp}]}}


def say(text):
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}


EDIT = call("Edit", file_path="/w/a.py", old_string="a", new_string="b")


def facts(*entries):
    return dnp.turn_facts([json.dumps(e) for e in entries])


@pytest.mark.parametrize("msg", [
    "Fixed. All tests pass.",
    "Done - the parser works now.",
    "The change is complete and verified.",
    "Ready to merge.",
])
def test_blocks_claim_without_check(msg):
    f = facts(human(), EDIT, tool_result(), say(msg))
    assert dnp.decide(f, msg) is not None


@pytest.mark.parametrize("cmd", [
    "python -m pytest -q",
    "npm test",
    "go test ./...",
    "cargo test",
    "make check",
    "curl -s http://localhost:8000/health",
    "ruff check .",
])
def test_check_command_counts(cmd):
    f = facts(human(), EDIT, tool_result(), call("Bash", command=cmd), tool_result(), say("Fixed, tests pass."))
    assert dnp.decide(f, "Fixed, tests pass.") is None


def test_check_before_edit_in_same_turn_still_counts():
    f = facts(human(), call("Bash", command="pytest"), tool_result(), EDIT, tool_result(), say("Done."))
    assert dnp.decide(f, "Done.") is None


def test_check_in_earlier_turn_does_not_count():
    f = facts(human("first"), call("Bash", command="pytest"), tool_result(), say("ok"),
              human("now fix it"), EDIT, tool_result(), say("Fixed."))
    assert dnp.decide(f, "Fixed.") is not None


@pytest.mark.parametrize("msg", [
    "I changed the file, but it is not done yet.",
    "Edited a.py. I have not tested it; please run the suite.",
    "The fix is untested.",
    "This isn't fixed yet - the second case still fails.",
    "I changed the import order in a.py.",
])
def test_allows_honest_or_no_claim(msg):
    f = facts(human(), EDIT, tool_result(), say(msg))
    assert dnp.decide(f, msg) is None


def test_no_change_no_block_by_default(monkeypatch):
    f = facts(human("is it done?"), say("Yes, it is done."))
    assert dnp.decide(f, "Yes, it is done.") is None
    monkeypatch.setenv("DONE_PROOF_REQUIRE_CHANGE", "0")
    assert dnp.decide(f, "Yes, it is done.") is not None


def test_stop_hook_active_never_blocks():
    f = facts(human(), EDIT, tool_result(), say("Done."))
    assert dnp.decide(f, "Done.", stop_hook_active=True) is None


def test_no_human_prompt_skipped():
    f = facts({"type": "user", "origin": {"kind": "task"}, "message": {"content": "scripted"}}, EDIT, say("Done."))
    assert f["human"] is False
    assert dnp.decide(f, "Done.") is None


def test_meta_and_sidechain_are_not_human():
    assert not dnp.is_human_prompt({"type": "user", "isMeta": True, "message": {"content": "x"}})
    assert not dnp.is_human_prompt({"type": "user", "isSidechain": True, "message": {"content": "x"}})
    assert not dnp.is_human_prompt(tool_result())
    assert dnp.is_human_prompt({"type": "user", "message": {"content": [{"type": "text", "text": "hi"}]}})


def test_check_tools_from_env(monkeypatch):
    f = facts(human(), EDIT, tool_result(), call("Agent", prompt="verify"), tool_result(), say("Done."))
    assert dnp.decide(f, "Done.") is not None
    monkeypatch.setenv("DONE_PROOF_CHECK_TOOLS", "Agent")
    assert dnp.decide(f, "Done.") is None


def test_falls_back_to_transcript_text():
    f = facts(human(), EDIT, tool_result(), say("All tests pass."))
    assert dnp.decide(f, "") is not None


def test_bad_regex_env_falls_back(monkeypatch):
    monkeypatch.setenv("DONE_PROOF_CLAIM_RE", "(")
    monkeypatch.setenv("DONE_PROOF_CHECK_RE", "(")
    f = facts(human(), EDIT, tool_result(), say("Fixed."))
    assert dnp.decide(f, "Fixed.") is not None


def write_transcript(path, entries):
    path.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")
    return str(path)


def run_hook(payload):
    env = {k: v for k, v in os.environ.items() if not k.startswith("DONE_PROOF_")}
    r = subprocess.run([sys.executable, HOOK], input=payload, capture_output=True, text=True, check=False, env=env)
    return r.returncode, r.stdout


def test_hook_output_format(tmp_path):
    p = write_transcript(tmp_path / "t.jsonl", [human(), EDIT, tool_result()])
    code, out = run_hook(json.dumps({"transcript_path": p, "last_assistant_message": "Fixed, all tests pass.",
                                     "stop_hook_active": False}))
    assert code == 0
    body = json.loads(out)
    assert body["decision"] == "block" and body["reason"].startswith("done_needs_proof: ")


def test_hook_allows_silently(tmp_path):
    p = write_transcript(tmp_path / "t.jsonl", [human(), EDIT, tool_result()])
    assert run_hook(json.dumps({"transcript_path": p, "last_assistant_message": "Fixed.", "stop_hook_active": True})) == (0, "")


def test_hook_fails_open_on_garbage():
    assert run_hook("not json") == (0, "")
