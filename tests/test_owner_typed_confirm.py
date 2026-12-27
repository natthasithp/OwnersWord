# SPDX-License-Identifier: MIT
"""What the hook reads from a transcript, joined with the order rule (made-up data)."""
import json
import re

import pytest

from ownersword.hooks import owner_typed_confirm as otc
from test_order import R

TOOL_RE = re.compile(r"^mcp__shop__([a-z_]+)$")


def said(minute, text, **k):
    return dict({"type": "user", "timestamp": "2026-01-01T10:%02d:00Z" % minute, "origin": {"kind": "human"}, "message": {"content": text}}, **k)


def shown(minute, draft_id):
    return {"type": "user", "timestamp": "2026-01-01T10:%02d:00Z" % minute, "message": {"content": [
        {"type": "tool_result", "tool_use_id": "t", "content": json.dumps({"draft_id": draft_id, "body": "send it"})}]}}


def used(minute, name):
    return {"type": "assistant", "timestamp": "2026-01-01T10:%02d:00Z" % minute, "message": {"content": [
        {"type": "tool_use", "id": "u", "name": "mcp__shop__" + name, "input": {}}]}}


def verdict(entries, confirm="send it", draft_id=412, tool="send_email", raw=None, **extra):
    def attest(p):
        why = R.attest(p["owner_confirm"], p["candidates"], tool, draft_id=draft_id, outsider_tools={"read_mail"})
        return {"ok": not why, "why": why}
    call = raw or {"tool_name": "mcp__shop__" + tool, "tool_input": {"draft_id": draft_id, "owner_confirm": confirm}}
    return otc.decide(dict(call, **extra), ["not json"] + [json.dumps(e) for e in entries], attest, TOOL_RE, "call_tool")[1]


START = [said(1, "write to the buyer"), shown(2, 412)]


def test_a_typed_order_passes():
    assert verdict(START + [said(3, "send it")]).startswith("ok")


@pytest.mark.parametrize("entries,why", [
    (START, "deny owner_said_wait"),
    (START + [said(3, "what does the mail say")], "deny not_in_owner_message"),
    (START + [said(3, "send it", isMeta=True)], "deny not_in_owner_message"),
    (START + [said(3, "send it", origin={"kind": "peer"})], "deny not_in_owner_message"),
    (START + [said(3, "send it", textNotTyped=True)], "deny not_in_owner_message"),
    (START + [said(3, "send it"), said(4, "actually wait")], "deny not_in_owner_message"),
    ([said(1, "send it"), used(2, "read_mail"), shown(3, 412)], "deny draft_not_shown"),
    ([shown(2, 412), said(3, "send it", textNotTyped=True)], "deny not_typed_by_owner"),
    ([shown(2, 412)], "deny no_owner_message")])
def test_everything_else_is_denied(entries, why):
    got = verdict(entries, "write to the buyer" if entries is START else "send it")
    assert got.startswith("deny"), got
    if entries is not START:
        assert got == why


def test_a_message_typed_while_the_chat_was_working():
    queued = {"type": "attachment", "timestamp": "2026-01-01T10:09:00Z", "attachment": {
        "type": "queued_command", "commandMode": "prompt", "prompt": "send it", "origin": {"kind": "human"}, "timestamp": "2026-01-01T10:03:00Z"}}
    assert verdict(START + [queued]).startswith("ok")
    assert verdict([said(0, "x"), shown(4, 412), queued]) == "deny draft_not_shown"           # typed at 10:03, before the draft
    queued["attachment"]["origin"] = {"kind": "peer"}
    assert verdict(START + [queued]).startswith("deny")


def test_a_subagent_never_confirms():
    assert verdict(START + [said(3, "send it")], agent_id="a1") == "deny subagent"


def test_first_calls_and_other_tools_pass():
    assert verdict([], draft_id=0) == "skip"
    assert verdict([], raw={"tool_name": "Bash", "tool_input": {"draft_id": 412}}) == "skip"


def test_a_wrapper_call_is_judged_by_the_inner_tool():
    raw = {"tool_name": "mcp__shop__call_tool", "tool_input": {"name": "send_email", "arguments": {"draft_id": 412, "owner_confirm": "made up"}}}
    assert verdict(START + [said(3, "send it")], raw=raw) == "deny not_in_owner_message"


def test_no_answer_is_no_judgement():
    call = {"tool_name": "mcp__shop__send_email", "tool_input": {"draft_id": 412, "owner_confirm": "send it"}}
    assert otc.decide(call, [], lambda p: None, TOOL_RE) == (None, "attest_unavailable")


def test_every_code_of_the_rule_has_a_text():
    assert {"draft_not_shown", "no_owner_message", "owner_said_wait", "not_typed_by_owner", "not_whole_order", "other_document", "other_draft",
            "not_in_owner_message"} == set(otc.WHY) and all("%s" in t for t in otc.WHY.values())
