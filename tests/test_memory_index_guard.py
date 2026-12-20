# SPDX-License-Identifier: MIT
import json
import os
import subprocess
import sys

import pytest

from ownersword.hooks import memory_index_guard as g

HOOK = os.path.join(os.path.dirname(g.__file__), "memory_index_guard.py")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in list(os.environ):
        if k.startswith("MEMIDX_"):
            monkeypatch.delenv(k, raising=False)


@pytest.fixture
def index(tmp_path):
    d = tmp_path / "memory"
    d.mkdir()
    p = d / "MEMORY.md"
    p.write_text("# Index\n- [a](a.md) first note\n", encoding="utf-8")
    return p


def test_long_new_line_denied(index):
    new = "- [b](b.md) " + "x" * 200
    assert g.check("Edit", {"file_path": str(index), "old_string": "", "new_string": new}) is not None


def test_short_new_line_allowed(index):
    assert g.check("Edit", {"file_path": str(index), "old_string": "- [a](a.md) first note",
                            "new_string": "- [a](a.md) first note\n- [b](b.md) second"}) is None


def test_existing_long_line_not_judged(index):
    long_line = "- [old](old.md) " + "y" * 300
    index.write_text("# Index\n%s\n" % long_line, encoding="utf-8")
    assert g.check("Edit", {"file_path": str(index), "old_string": "# Index",
                            "new_string": "# Memory index"}) is None
    content = "# Index\n%s\n- [n](n.md) new\n" % long_line
    assert g.check("Write", {"file_path": str(index), "content": content}) is None


def test_current_text_can_be_passed_in(index):
    current = "# Index\n"
    assert g.check("Write", {"file_path": str(index), "content": current + "- " + "q" * 400 + "\n"},
                   current=current) is not None


def test_byte_cap_on_growth_only(index, monkeypatch):
    monkeypatch.setenv("MEMIDX_BYTES_MAX", "60")
    assert g.check("Edit", {"file_path": str(index), "old_string": "",
                            "new_string": "\n- [c](c.md) a line that pushes it over"}) is not None
    big = "# Index\n" + "".join("- [n%d](n.md) line\n" % i for i in range(10))
    index.write_text(big, encoding="utf-8")
    assert g.check("Edit", {"file_path": str(index), "old_string": "- [n9](n.md) line\n", "new_string": ""}) is None


def test_line_cap(index, monkeypatch):
    monkeypatch.setenv("MEMIDX_LINES_MAX", "3")
    assert g.check("MultiEdit", {"file_path": str(index), "edits": [
        {"old_string": "- [a](a.md) first note", "new_string": "- [a](a.md) first note\n- [b](b.md) b\n- [c](c.md) c"}
    ]}) is not None


def test_other_files_ignored(tmp_path):
    other = tmp_path / "notes.md"
    assert g.check("Write", {"file_path": str(other), "content": "- " + "z" * 500}) is None


def test_index_name_needs_parent_dir(tmp_path):
    p = tmp_path / "MEMORY.md"
    assert g.check("Write", {"file_path": str(p), "content": "- " + "z" * 500}) is None


def test_new_note_frontmatter(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMIDX_NOTES_DIR", str(tmp_path))
    monkeypatch.setenv("MEMIDX_REQUIRE_KEY", "scope")
    monkeypatch.setenv("MEMIDX_REQUIRE_VALUES", "system,private")
    note = os.path.join(str(tmp_path), "lesson.md")
    assert g.check("Write", {"file_path": note, "content": "# no frontmatter\n"}) is not None
    assert g.check("Write", {"file_path": note, "content": "---\nscope: team\n---\nbody\n"}) is not None
    assert g.check("Write", {"file_path": note, "content": "---\nname: x\nscope: system\n---\nbody\n"}) is None
    with open(note, "w", encoding="utf-8") as fh:
        fh.write("old")
    assert g.check("Write", {"file_path": note, "content": "rewrite of an existing note"}) is None


def test_frontmatter_parser():
    assert g.frontmatter("---\na: 1\nb: 'two'\n  nested: x\n---\nbody") == {"a": "1", "b": "two"}
    assert g.frontmatter("no block") == {}


def test_hook_deny_format_and_fail_open(index):
    payload = {"tool_name": "Edit", "tool_input": {"file_path": str(index), "old_string": "",
                                                   "new_string": "- " + "w" * 300}}
    env = {k: v for k, v in os.environ.items() if not k.startswith("MEMIDX_")}
    r = subprocess.run([sys.executable, HOOK], input=json.dumps(payload), capture_output=True, text=True, env=env)
    spec = json.loads(r.stdout)["hookSpecificOutput"]
    assert r.returncode == 0 and spec["permissionDecision"] == "deny"
    r = subprocess.run([sys.executable, HOOK], input="{broken", capture_output=True, text=True, env=env)
    assert (r.returncode, r.stdout) == (0, "")
