# SPDX-License-Identifier: MIT
import json
import os
import subprocess
import sys

import pytest

from ownersword.hooks import wait_guard

HOOK = os.path.join(os.path.dirname(wait_guard.__file__), "wait_guard.py")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ("WAIT_GUARD_LONG_JOB", "WAIT_GUARD_SAFE_ARGS", "WAIT_GUARD_FOREGROUND", "WAIT_GUARD_LOCK_RE"):
        monkeypatch.delenv(k, raising=False)


@pytest.mark.parametrize("cmd", [
    "while pgrep -f build_all; do sleep 5; done",
    "until ! pgrep -f 'build_all'; do sleep 5; done",
    "while ps aux | grep make_release; do sleep 3; done",
    "while [ -e /tmp/job.lock ]; do sleep 5; done",
    "timeout 600 bash scripts/deploy.sh",
    "for i in 1 2 3; do bash scripts/deploy.sh && break; done",
])
def test_denies(cmd):
    assert wait_guard.check(cmd, background=True) is not None


def test_long_job_in_foreground_denied_background_allowed():
    assert wait_guard.check("bash scripts/deploy.sh", background=False) is not None
    assert wait_guard.check("bash scripts/deploy.sh", background=True) is None


def test_foreground_switch(monkeypatch):
    monkeypatch.setenv("WAIT_GUARD_FOREGROUND", "0")
    assert wait_guard.check("bash scripts/deploy.sh", background=False) is None


@pytest.mark.parametrize("cmd", [
    "until [ -f /tmp/deploy.done ]; do sleep 15; done; cat /tmp/deploy.done",
    "while pgrep -x make; do sleep 5; done",
    "while ps aux | grep make_release | grep -v grep; do sleep 3; done",
    "while pgrep -f '[b]uild_all'; do sleep 5; done",
    "bash scripts/deploy.sh --help",
    "git log --oneline -3",
    "echo 'timeout 600 bash scripts/deploy.sh'",
])
def test_allows(cmd):
    assert wait_guard.check(cmd, background=False) is None


def test_long_job_pattern_from_env(monkeypatch):
    monkeypatch.setenv("WAIT_GUARD_LONG_JOB", r"release\.sh")
    assert wait_guard.check("timeout 60 ./release.sh", background=True) is not None
    assert wait_guard.check("timeout 60 bash scripts/deploy.sh", background=True) is None


def run_hook(payload):
    env = {k: v for k, v in os.environ.items() if not k.startswith("WAIT_GUARD_")}
    r = subprocess.run([sys.executable, HOOK], input=payload, capture_output=True, text=True, check=False, env=env)
    return r.returncode, r.stdout


def test_hook_output_format():
    code, out = run_hook(json.dumps({"tool_input": {"command": "timeout 900 bash deploy.sh"}}))
    assert code == 0
    spec = json.loads(out)["hookSpecificOutput"]
    assert spec["hookEventName"] == "PreToolUse" and spec["permissionDecision"] == "deny"
    assert "until [ -f /tmp/<name>.done ]" in spec["permissionDecisionReason"]


def test_hook_allows_silently():
    assert run_hook(json.dumps({"tool_input": {"command": "ls -la", "run_in_background": False}})) == (0, "")


def test_hook_fails_open_on_garbage():
    assert run_hook("not json") == (0, "")
