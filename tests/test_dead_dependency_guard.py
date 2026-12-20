# SPDX-License-Identifier: MIT
import json
import os
import subprocess
import sys

import pytest

from ownersword.hooks import dead_dependency_guard as ddg

HOOK = os.path.join(os.path.dirname(ddg.__file__), "dead_dependency_guard.py")

CONFIG = {"retired": [
    {"host": "api.old-push.example", "instead": "notify.send()"},
    {"import": "legacy_mailer", "instead": "mail.outbox", "note": "retired 2026-08"},
    {"command": "oldctl", "instead": "newctl"},
    {"pattern": r"\bOLD_SERVICE_TOKEN\b", "instead": "the new key"},
]}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ("DEAD_DEP_CONFIG", "DEAD_DEP_SKIP_PATHS", "DEAD_DEP_LOG"):
        monkeypatch.delenv(k, raising=False)


@pytest.fixture()
def entries(tmp_path):
    p = tmp_path / "dead.json"
    p.write_text(json.dumps(CONFIG), encoding="utf-8")
    return ddg.load_config(str(p))


@pytest.mark.parametrize("tool,ti,expect", [
    ("Bash", {"command": "curl https://api.old-push.example/v1/send"}, "notify.send()"),
    ("Bash", {"command": "oldctl restart web"}, "newctl"),
    ("Bash", {"command": "cd /srv && oldctl status"}, "newctl"),
    ("Bash", {"command": "sudo /usr/local/bin/oldctl up"}, "newctl"),
    ("Write", {"file_path": "/w/a.py", "content": "import os\nfrom legacy_mailer import send\n"}, "mail.outbox"),
    ("Write", {"file_path": "/w/a.py", "content": "import json, legacy_mailer\n"}, "mail.outbox"),
    ("Write", {"file_path": "/w/a.js", "content": "const m = require('legacy_mailer')\n"}, "mail.outbox"),
    ("Edit", {"file_path": "/w/a.py", "old_string": "x = 1", "new_string": "t = env['OLD_SERVICE_TOKEN']"}, "the new key"),
    ("MultiEdit", {"file_path": "/w/a.py", "edits": [{"old_string": "a", "new_string": "b"},
                                                     {"old_string": "c", "new_string": "import legacy_mailer"}]}, "mail.outbox"),
    ("NotebookEdit", {"notebook_path": "/w/n.ipynb", "new_source": "!oldctl ls"}, "newctl"),
])
def test_denies(entries, tool, ti, expect):
    why = ddg.check(tool, ti, entries)
    assert why is not None and expect in why


def test_note_in_reason(entries):
    why = ddg.check("Write", {"file_path": "/w/a.py", "content": "import legacy_mailer"}, entries)
    assert "retired 2026-08" in why


@pytest.mark.parametrize("tool,ti", [
    ("Bash", {"command": "newctl restart web"}),
    ("Bash", {"command": "oldctl-migrate --dry-run"}),
    ("Bash", {"command": "curl https://api.old-push.example.org.mirror.test/x"}),
    ("Write", {"file_path": "/w/a.py", "content": "# legacy_mailer was retired; use mail.outbox\nimport mail\n"}),
    ("Write", {"file_path": "/w/a.js", "content": "// oldctl is gone\nrun('newctl')\n"}),
    ("Write", {"file_path": "/w/README.md", "content": "We used to run oldctl here."}),
    ("Write", {"file_path": "/w/a.py", "content": "import legacy_mailer_compat\n"}),
    ("Edit", {"file_path": "/w/a.py", "old_string": "import legacy_mailer\nx = 1", "new_string": "import legacy_mailer\nx = 2"}),
])
def test_allows(entries, tool, ti):
    assert ddg.check(tool, ti, entries) is None


def test_config_file_itself_is_skipped(tmp_path, entries):
    p = str(tmp_path / "dead.json")
    assert ddg.check("Write", {"file_path": p, "content": json.dumps(CONFIG)}, entries, p) is None


def test_skip_paths_from_env(monkeypatch, entries):
    monkeypatch.setenv("DEAD_DEP_SKIP_PATHS", r"/tests/")
    assert ddg.check("Write", {"file_path": "/w/tests/t.py", "content": "import legacy_mailer"}, entries) is None
    assert ddg.check("Write", {"file_path": "/w/README.md", "content": "import legacy_mailer"}, entries) is not None


def test_load_config_fails_open(tmp_path):
    assert ddg.load_config(None) == []
    assert ddg.load_config(str(tmp_path / "missing.json")) == []
    bad = tmp_path / "bad.json"
    bad.write_text("[not json", encoding="utf-8")
    assert ddg.load_config(str(bad)) == []
    odd = tmp_path / "odd.json"
    odd.write_text(json.dumps({"retired": [{"pattern": "("}, "x", {"note": "no key"}, {"host": "a.example"}]}), encoding="utf-8")
    assert len(ddg.load_config(str(odd))) == 1


def test_no_entries_allows():
    assert ddg.check("Bash", {"command": "oldctl"}, []) is None


def run_hook(payload, extra_env=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("DEAD_DEP_")}
    env.update(extra_env or {})
    r = subprocess.run([sys.executable, HOOK], input=payload, capture_output=True, text=True, check=False, env=env)
    return r.returncode, r.stdout


def test_hook_output_format(tmp_path):
    p = tmp_path / "dead.json"
    p.write_text(json.dumps(CONFIG), encoding="utf-8")
    code, out = run_hook(json.dumps({"tool_name": "Bash", "tool_input": {"command": "oldctl up"}}),
                         {"DEAD_DEP_CONFIG": str(p)})
    assert code == 0
    spec = json.loads(out)["hookSpecificOutput"]
    assert spec["hookEventName"] == "PreToolUse" and spec["permissionDecision"] == "deny"
    assert spec["permissionDecisionReason"].startswith("dead_dependency_guard: ") and "newctl" in spec["permissionDecisionReason"]


def test_hook_allows_silently(tmp_path):
    p = tmp_path / "dead.json"
    p.write_text(json.dumps(CONFIG), encoding="utf-8")
    assert run_hook(json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}}), {"DEAD_DEP_CONFIG": str(p)}) == (0, "")


def test_hook_fails_open_on_garbage():
    assert run_hook("not json") == (0, "")
