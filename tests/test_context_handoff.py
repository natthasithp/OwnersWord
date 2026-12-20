# SPDX-License-Identifier: MIT
import json
import os
import subprocess
import sys

import pytest

from ownersword.hooks import context_handoff

HOOK = os.path.join(os.path.dirname(context_handoff.__file__), "context_handoff.py")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ("CONTEXT_HANDOFF_AT", "CONTEXT_HANDOFF_NOTE_DIR", "CONTEXT_HANDOFF_ADVICE", "CONTEXT_HANDOFF_LOG"):
        monkeypatch.delenv(k, raising=False)


def assistant(inp, read=0, create=0, sidechain=False):
    return {"type": "assistant", "isSidechain": sidechain, "message": {"usage": {
        "input_tokens": inp, "cache_read_input_tokens": read, "cache_creation_input_tokens": create}}}


def write_transcript(path, entries):
    path.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")
    return str(path)


def test_tokens_of_sums_usage():
    assert context_handoff.tokens_of(assistant(10, 100_000, 50)) == 100_060


@pytest.mark.parametrize("entry", [
    {"type": "user", "message": {"content": "hi"}},
    assistant(10, 5, sidechain=True),
    {"type": "assistant", "message": {"content": "no usage"}},
    "not a dict",
])
def test_tokens_of_ignores(entry):
    assert context_handoff.tokens_of(entry) is None


def test_context_tokens_reads_newest(tmp_path):
    p = write_transcript(tmp_path / "t.jsonl", [assistant(1, 1000), assistant(1, 9000), assistant(1, 50, sidechain=True)])
    assert context_handoff.context_tokens(p) == 9001


def test_context_tokens_missing_file(tmp_path):
    assert context_handoff.context_tokens(str(tmp_path / "none.jsonl")) == 0


def test_advice_threshold():
    assert context_handoff.advice(149_999, 150_000) is None
    assert context_handoff.advice(200_000, 0) is None
    text = context_handoff.advice(200_000, 150_000)
    assert "200,000" in text or "200000" in text
    assert "fresh session" in text


def test_advice_names_note_path():
    text = context_handoff.advice(200_000, 150_000, "/notes/abc.md")
    assert "/notes/abc.md" in text


def test_write_note_once_and_safe_name(tmp_path):
    folder = tmp_path / "notes"
    p = context_handoff.write_note(str(folder), "../../evil id", 200_000, "/work", "/t.jsonl")
    assert os.path.dirname(p) == str(folder)
    assert "/" not in os.path.basename(p)
    body = open(p, encoding="utf-8").read()
    assert "## Next steps" in body and "200" in body
    open(p, "w", encoding="utf-8").write("kept")
    context_handoff.write_note(str(folder), "../../evil id", 300_000, "/work", "/t.jsonl")
    assert open(p, encoding="utf-8").read() == "kept"


def run_hook(payload, extra_env=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("CONTEXT_HANDOFF_")}
    env.update(extra_env or {})
    r = subprocess.run([sys.executable, HOOK], input=payload, capture_output=True, text=True, check=False, env=env)
    return r.returncode, r.stdout


def test_hook_output_format(tmp_path):
    p = write_transcript(tmp_path / "t.jsonl", [assistant(10, 180_000)])
    notes = tmp_path / "notes"
    code, out = run_hook(json.dumps({"transcript_path": p, "session_id": "s1", "cwd": "/w"}),
                         {"CONTEXT_HANDOFF_NOTE_DIR": str(notes)})
    assert code == 0
    spec = json.loads(out)["hookSpecificOutput"]
    assert spec["hookEventName"] == "UserPromptSubmit"
    assert spec["additionalContext"].startswith("context_handoff: ")
    assert (notes / "s1.md").exists()


def test_hook_allows_silently(tmp_path):
    p = write_transcript(tmp_path / "t.jsonl", [assistant(10, 1000)])
    assert run_hook(json.dumps({"transcript_path": p, "session_id": "s1"})) == (0, "")


def test_hook_fails_open_on_garbage():
    assert run_hook("not json") == (0, "")
