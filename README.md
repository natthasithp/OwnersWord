# OwnersWord

**One gate for AI agents: the owner sees the exact draft and orders once, in their own typed words. Everything else the
agent decides and does by itself.**

Built for a one-person company run with AI agents. It is shaped by how one owner really uses it every day; if you work the same
way, it should fit you too. The owner's own live system imports this package, it is no separate edition for the public. Your words, tool names and number formats are settings. Python 3.10+, standard library only, MIT licensed.

| Piece | What it does | Harm it prevents |
|---|---|---|
| `ownersword.order` | is this typed text the owner's order for this action and this draft? | "did you send it?" or "send" under a payment taken as a yes |
| `ownersword.hooks.owner_typed_confirm` | for a Claude Code hook: what the owner really typed, and which drafts were shown before it | the model, a script or an injected email writing its own "send it" |
| `ownersword.hooks.compact_carry` | helper, blocks nothing: keeps the human's words, edited files and commits across context compaction | |
| `ownersword.hooks.db_schema_hint` | helper, blocks nothing: real table and column names after a wrong guess in `psql` | |

```bash
pip install ownersword
```

## How the gate works

A tool that sends, pays, signs or cancels runs in two calls. Call 1 stores a draft and returns its number and a preview. Call 2
carries `draft_id` and `owner_confirm`, the owner's own words. **Storing drafts is yours**: use the database you have, run each
draft once, and refuse call 2 when `args_hash` differs. OwnersWord answers the question in between: is this really the order?

## The order rule

```python
import my_words                                   # start from examples/english_words.py
from ownersword.order import Rule

rule = Rule(my_words)
why = rule.attest(owner_confirm, messages, tool="send_email", draft_id=412, about=preview)
# "" = an order. Otherwise: owner_said_wait, not_in_owner_message, not_whole_order, other_draft, other_document,
# draft_not_shown, not_typed_by_owner, no_owner_message
```

- A line counts only when it **starts with a go word for this kind of action**. "send" is no order to pay, "sign" none to send.
  General words ("yes", "approve") fit any draft.
- Beside the go word only a **closed list** of words may stand, numbers, and what the draft itself shows ("send to Dana" when the
  draft goes to Dana). A question, a condition, a later time, "send me ..." or an unknown word means: ask again.
- **Every other line** of the message is judged too: "send it / wait" is no order.
- Only the **latest** message the owner typed counts, and the draft was shown before it. Pasted blocks, quoted lines, tool
  results and messages from other agents never count.
- "change 7 May to 8 May and send" may carry an edited text: `rule.edit_of` accepts only the change that is written there.

**Your words are settings.** `ownersword.order.WORDS` lists every name and what it holds; `examples/english_words.py` is a small
English set to copy. There are no built-in words: a missing setting is an error at the start, not a silent default. Put every form
you really type, and every form that must be refused, in a test of your own.

## The Claude Code hook

Where the owner's typed messages can be read, a hook checks each confirming call. Your hook file:

```python
import json, re, sys
import my_words
from ownersword.hooks.owner_typed_confirm import decide
from ownersword.order import Rule

TOOLS = re.compile(r"^mcp__shop__([a-z_]+)$")     # group 1 = the short tool name
data = json.load(sys.stdin)

def attest(p):                                    # look the draft up in your store: its tool and what it shows
    draft = my_store.get(p["draft_id"])
    why = Rule(my_words).attest(p["owner_confirm"], p["candidates"], draft.tool, draft_id=draft.id, about=draft.preview)
    return {"ok": not why, "why": why}

reason, _note = decide(data, open(data["transcript_path"], encoding="utf-8"), attest, TOOLS)
if reason:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": reason}}))
```

Register it as a `PreToolUse` hook for those tools. A subagent never confirms. A hook that crashes does not stop Claude Code, so
let `attest` also mark the draft in your store, and let call 2 refuse a draft without that mark. A draft counts as shown when
`draft_id: 412` or `#412` stands in the conversation before the message; the hook cannot see whether the owner read it.

## Helpers (optional)

They block nothing, and any internal error means no output.

```json
{
  "hooks": {
    "PreCompact": [{"hooks": [{"type": "command", "command": "python3 -m ownersword.hooks.compact_carry --save"}]}],
    "SessionStart": [{"matcher": "compact", "hooks": [{"type": "command", "command": "python3 -m ownersword.hooks.compact_carry --inject"}]}],
    "PostToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 -m ownersword.hooks.db_schema_hint"}]}],
    "PostToolUseFailure": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 -m ownersword.hooks.db_schema_hint"}]}]
  }
}
```

Their settings (`COMPACT_CARRY_*`, `DB_SCHEMA_HINT_*`) are listed at the top of each file. `compact_carry` uses no model and
writes its notes with mode 600. `db_schema_hint` never pastes anything from the command into SQL.

## Upgrading

0.7.0 replaces the gate of 0.6: `ownersword.send_gate`, `ownersword.bridge` and `ownersword.words` are gone, and the hook is a
function you call, not a program. If you use those, stay on 0.6.1 (`pip install "ownersword==0.6.1"`). The helpers stay.

## Tests

```bash
pip install pytest
python3 -m pytest -q tests
```
