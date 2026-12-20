# SPDX-License-Identifier: MIT
import json
import os
import subprocess
import sys

import pytest

from ownersword.hooks import tool_first

HOOK = os.path.join(os.path.dirname(tool_first.__file__), "tool_first.py")

RULES = [
    {"pattern": r"from PIL import .*ImageDraw", "use": "imgtool-cli", "why": "text on images", "unless": r"imgtool-cli"},
    {"pattern": r"\bsoffice\b.*--convert-to\s+pdf", "use": "scripts/convert.py", "tools": ["Bash"]},
]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ("TOOL_FIRST_RULES", "TOOL_FIRST_MARKER", "TOOL_FIRST_WRITE_EXT", "TOOL_FIRST_LOG"):
        monkeypatch.delenv(k, raising=False)


@pytest.mark.parametrize("tool,ti", [
    ("Bash", {"command": "python3 -c 'from PIL import Image, ImageDraw'"}),
    ("Bash", {"command": "soffice --headless --convert-to pdf deck.pptx"}),
    ("Write", {"file_path": "/w/draw.py", "content": "from PIL import Image, ImageDraw\n"}),
])
def test_denies(tool, ti):
    why = tool_first.check(tool, ti, RULES)
    assert why is not None and ("imgtool-cli" in why or "scripts/convert.py" in why)


@pytest.mark.parametrize("tool,ti", [
    ("Bash", {"command": "ls -la"}),
    ("Bash", {"command": "imgtool-cli run x.png; python3 -c 'from PIL import Image, ImageDraw'"}),
    ("Bash", {"command": "python3 -c 'from PIL import ImageDraw'  # tool-first: cli cannot do curved text"}),
    ("Write", {"file_path": "/w/notes.md", "content": "from PIL import ImageDraw"}),
    ("Write", {"file_path": "/w/build.sh", "content": "soffice --headless --convert-to pdf a.pptx"}),
    ("Edit", {"file_path": "/w/x.py", "new_string": "from PIL import ImageDraw"}),
])
def test_allows(tool, ti):
    assert tool_first.check(tool, ti, RULES) is None


def test_marker_needs_a_reason():
    assert tool_first.check("Bash", {"command": "python3 -c 'from PIL import ImageDraw' # tool-first:"}, RULES) is not None


def test_no_rules_allows_everything():
    assert tool_first.check("Bash", {"command": "from PIL import ImageDraw"}, []) is None


def test_load_rules_fails_open(tmp_path):
    assert tool_first.load_rules(None) == []
    assert tool_first.load_rules(str(tmp_path / "missing.json")) == []
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert tool_first.load_rules(str(bad)) == []
    odd = tmp_path / "odd.json"
    odd.write_text(json.dumps([{"pattern": "x"}, "y", {"pattern": "a", "use": "b"}]), encoding="utf-8")
    assert tool_first.load_rules(str(odd)) == [{"pattern": "a", "use": "b"}]


def test_bad_regex_is_skipped():
    assert tool_first.check("Bash", {"command": "anything"}, [{"pattern": "(", "use": "x"}]) is None


def test_write_ext_from_env(monkeypatch):
    monkeypatch.setenv("TOOL_FIRST_WRITE_EXT", ".md")
    assert tool_first.check("Write", {"file_path": "/w/a.md", "content": "from PIL import ImageDraw"}, RULES) is not None
    assert tool_first.check("Write", {"file_path": "/w/a.py", "content": "from PIL import ImageDraw"}, RULES) is None


def run_hook(payload, extra_env=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("TOOL_FIRST_")}
    env.update(extra_env or {})
    r = subprocess.run([sys.executable, HOOK], input=payload, capture_output=True, text=True, check=False, env=env)
    return r.returncode, r.stdout


def test_hook_output_format(tmp_path):
    rules = tmp_path / "rules.json"
    rules.write_text(json.dumps(RULES), encoding="utf-8")
    code, out = run_hook(json.dumps({"tool_name": "Bash", "tool_input": {"command": "soffice --convert-to pdf a.pptx"}}),
                         {"TOOL_FIRST_RULES": str(rules)})
    assert code == 0
    spec = json.loads(out)["hookSpecificOutput"]
    assert spec["hookEventName"] == "PreToolUse" and spec["permissionDecision"] == "deny"
    assert spec["permissionDecisionReason"].startswith("tool_first: ") and "scripts/convert.py" in spec["permissionDecisionReason"]


def test_hook_allows_silently(tmp_path):
    rules = tmp_path / "rules.json"
    rules.write_text(json.dumps(RULES), encoding="utf-8")
    assert run_hook(json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}}), {"TOOL_FIRST_RULES": str(rules)}) == (0, "")


def test_hook_fails_open_on_garbage():
    assert run_hook("not json") == (0, "")
