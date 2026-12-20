# SPDX-License-Identifier: MIT
"""bridge.py - record-then-replay: an agent prepares a whole job, a human approves it as one unit.

Failure it prevents: an event-driven agent (a new email, a chat message, a dropped file) that may call
write tools directly will, sooner or later, act on a misread or injected instruction. Asking the human
to approve every call one by one instead drowns them in prompts. This bridge sits between the agent and
its tools:

  * read tools run live, so the agent works from real data
  * write tools are RECORDED, never executed; each returns a placeholder ("PENDING-1", "PENDING-2", ...)
    that later calls may use as an argument, so the agent can chain "create the order, then email it"
  * NEVER tools (sign, approve, delete, transfer money ...) are refused, whatever else is configured
  * the recorded calls become one approval package (ordered calls + fingerprint)
  * on approval the package goes through the two-call send gate (send_gate.SendGate): the human sees one
    preview and confirms once; the calls then replay in order, placeholders replaced by real results.

Pure Python, standard library only.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

PLACEHOLDER = re.compile(r"PENDING-(\d+)")
PACKAGE_TOOL = "approval_package"


@dataclass
class RecordedCall:
    seq: int
    tool: str
    args: dict
    placeholder: str


def _contains_placeholder(value: Any) -> bool:
    return bool(PLACEHOLDER.search(json.dumps(value, ensure_ascii=False, default=str)))


def substitute(value: Any, resolved: dict) -> Any:
    """Replace every PENDING-n inside strings (recursively) with str(resolved[placeholder])."""
    if isinstance(value, str):
        if value in resolved:
            return resolved[value]  # a bare placeholder keeps the real value's type
        return PLACEHOLDER.sub(lambda m: str(resolved.get(m.group(0), m.group(0))), value)
    if isinstance(value, list):
        return [substitute(v, resolved) for v in value]
    if isinstance(value, dict):
        return {k: substitute(v, resolved) for k, v in value.items()}
    return value


def fingerprint(calls: list) -> str:
    blob = json.dumps([[c.tool, c.args] for c in calls], sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def default_resolve(result: Any) -> Any:
    """Real id from a write result: result["id"] for a dict, else the result itself."""
    return result.get("id") if isinstance(result, dict) else result


@dataclass
class Bridge:
    read_tools: dict                       # name -> callable(args) -> result
    write_tools: set                       # names that are recorded, never run here
    never: set = field(default_factory=set)
    calls: list = field(default_factory=list)

    def call(self, name: str, args: dict | None = None) -> dict:
        args = dict(args or {})
        if name in self.never:
            return {"ok": False, "error": "refused", "message": "%s is never available to the agent" % name}
        if name in self.write_tools:
            seq = len(self.calls) + 1
            rec = RecordedCall(seq=seq, tool=name, args=args, placeholder="PENDING-%d" % seq)
            unknown = [m.group(0) for m in PLACEHOLDER.finditer(json.dumps(args, default=str))
                       if int(m.group(1)) >= seq]
            if unknown:
                return {"ok": False, "error": "unknown_placeholder",
                        "message": "%s does not exist yet" % ", ".join(sorted(set(unknown)))}
            self.calls.append(rec)
            return {"ok": True, "recorded": True, "id": rec.placeholder,
                    "message": "recorded for approval, not executed; use %s in later calls" % rec.placeholder}
        if name in self.read_tools:
            if _contains_placeholder(args):
                return {"ok": False, "error": "pending_reference",
                        "message": "a read cannot use a PENDING id; that record does not exist until approval"}
            return {"ok": True, "result": self.read_tools[name](args)}
        return {"ok": False, "error": "unknown_tool", "message": "%s is not offered" % name}

    def package(self, summary: str = "") -> dict:
        return {"summary": summary, "calls": [asdict(c) for c in self.calls], "fingerprint": fingerprint(self.calls)}


def render_preview(package: dict) -> str:
    lines = [package.get("summary") or "Approval package", ""]
    for c in package.get("calls") or []:
        lines.append("%s  %s %s" % (c["placeholder"], c["tool"], json.dumps(c["args"], ensure_ascii=False,
                                                                            sort_keys=True, default=str)))
    lines.append("")
    lines.append("fingerprint %s" % package.get("fingerprint", "")[:16])
    return "\n".join(lines)


def _replay(executors: dict, resolve_fn: Callable[[Any], Any]) -> Callable[[dict], dict]:
    def action(args: dict) -> dict:
        pkg = args["package"]
        calls = [RecordedCall(**c) for c in pkg.get("calls") or []]
        if fingerprint(calls) != pkg.get("fingerprint"):
            raise ValueError("package fingerprint mismatch")
        missing = sorted({c.tool for c in calls if c.tool not in executors})
        if missing:
            raise ValueError("no executor for: %s" % ", ".join(missing))
        resolved: dict = {}
        done = []
        for c in calls:
            try:
                result = executors[c.tool](substitute(c.args, resolved))
            except Exception as e:  # noqa: BLE001 - stop at the first failure and report how far it got
                return {"completed": done, "failed_at": c.placeholder, "error": "%s: %s" % (type(e).__name__, e)}
            resolved[c.placeholder] = resolve_fn(result)
            done.append({"placeholder": c.placeholder, "tool": c.tool, "result": result})
        return {"completed": done, "failed_at": None}
    return action


def _preview_args(args: dict) -> str:
    """The gate hands the preview function its stored args ({"package": ...})."""
    return render_preview(args.get("package") or {})


def submit(gate, package: dict, caller: str = "") -> dict:
    """Call 1 of the send gate: store the package as ONE draft, return {draft_id, preview}."""
    return gate.call(PACKAGE_TOOL, {"package": package}, _preview_args, lambda _a: None, caller=caller)


def approve(gate, package: dict, draft_id: int, owner_confirm: str, executors: dict,
            resolve_fn: Callable[[Any], Any] = default_resolve, caller: str = "") -> dict:
    """Call 2 of the send gate: the same package + the human's words; on success every call replays in order.

    Replay stops at the first failing call and returns it as result["failed_at"]; the draft is consumed
    either way, because the calls before it already ran. Build a new package for the rest.
    """
    args = {"package": package, "draft_id": draft_id, "owner_confirm": owner_confirm}
    return gate.call(PACKAGE_TOOL, args, _preview_args, _replay(executors, resolve_fn), caller=caller)
