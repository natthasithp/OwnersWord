# OwnersWord

Lets an AI agent send, sign, pay or cancel only when the owner ordered it, in words the owner typed.

The agent prepares a draft, the owner sees it and orders once. The weak point is the word "ordered": a model can write "send it" itself, or copy it from
a mail it just read. OwnersWord decides whether a typed text is an order for this action and this draft, and for Claude Code it reads from the session what
the owner really typed.

In our own system, every draft that needs the owner's order goes through this package. The order rule runs on the server next to the stored drafts, and the Claude Code hook runs on every
confirming call. If the package is missing or broken, the call is denied. We also use the two helper hooks described [below](#helper-hooks). The words, in Thai and
English, the tool names and the number formats are our own settings, and so is the table of drafts.

## Install

```bash
pip install ownersword
```

Python 3.10 or newer, standard library only.

| Module | What it does |
|---|---|
| `ownersword.order` | is this typed text the owner's order for this action and this draft? |
| `ownersword.hooks.owner_typed_confirm` | for a Claude Code hook: what the owner really typed, and which drafts were shown before it |
| `ownersword.hooks.compact_carry` | helper: keeps the owner's words, edited files and commits when Claude Code compacts the conversation |
| `ownersword.hooks.db_schema_hint` | helper: shows real table and column names after a wrong guess in `psql` |

## How it is used

A tool that sends, pays, signs or cancels runs in two calls. Call 1 stores a draft and returns its number and a preview. Call 2 carries `draft_id` and
`owner_confirm`, the owner's own words. Storing drafts is yours: use the database you have, run each draft once, and refuse call 2 when
`ownersword.order.args_hash` of its arguments differs from the stored one.

## Example

Copy [`english_words.py`](https://github.com/natthasithp/OwnersWord/blob/main/examples/english_words.py) to `my_words.py`, then:

```python
import my_words
from ownersword.order import Rule

rule = Rule(my_words)

def ask(text, tool="send_email"):
    typed = {"text": text, "typed": True, "shown_before": True, "seen_ids": [412], "calls_after": []}
    return rule.attest(text, [typed], tool=tool, draft_id=412, about="To: Dana. The offer is attached.")

ask("send it")                         # ''  = an order
ask("send to Dana")                    # ''
ask("send to Bob")                     # 'owner_said_wait'
ask("did you send it?")                # 'owner_said_wait'
ask("send it", tool="pay_invoice")     # 'owner_said_wait': "send" is no order to pay
```

In a real hook the list of messages comes from `owner_candidates`, see [the hook](#the-claude-code-hook). An empty answer is an order. The others are
`owner_said_wait`, `not_in_owner_message`, `not_whole_order`, `other_draft`, `other_document`, `draft_not_shown`, `not_typed_by_owner`, `no_owner_message` and
`check_failed`.

- A line counts only when it starts with a go word for this kind of action. General words ("yes", "approve") fit any draft.
- Beside the go word only a closed list of words may stand, numbers, and what the draft itself shows. A question, a condition, a later time, "send me ..." or an
  unknown word means: ask again.
- Every other line of the message is judged too: "send it" with "wait" on the next line is no order.
- Only the latest message the owner typed counts, and the draft was shown before it. Pasted blocks, quoted lines, tool results and messages from other agents
  never count.
- "change 7 May to 8 May and send" may carry an edited text. `attest` answers only whether it is an order; `rule.edit_of` compares the texts and accepts only the
  change that is written there.
- A payment order may name an amount, and at least one amount it names must be one the draft states. "pay 41,300" is refused for a draft of 41,500, and
  "pay 41500" and "pay" are orders. This goes for the kinds you list in `AMOUNT_KINDS`.

### The Claude Code hook

`my_store` is your table of drafts:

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

Register it as a `PreToolUse` hook for those tools. A subagent never confirms.

### Helper hooks

They block nothing, and any internal error means no output. Use the `python3` of the environment where OwnersWord is installed.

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

`compact_carry` uses no model and writes its notes with mode 600. `db_schema_hint` never pastes anything from the command into SQL.

## Settings

**Your words.** `ownersword.order.WORDS` lists every name and what it holds. There are no built-in words: a missing setting is an error at the start, not a
silent default. Four settings may be left out:

| Setting | What it holds |
|---|---|
| `AMOUNTS` | a function that reads the amounts a draft states. Without it, any number in a draft that shows money is accepted, and only forms like 41,500, 41500.00 or $41500 count as money: a draft that says "41500 dollars" is not compared |
| `CURRENCY` | the words after an amount, such as "dollars" |
| `SUM` | the words before an amount, such as "total" |
| `UNIT` | the words after a quantity, such as "kg": "41300 kg" is no draft number, except in an order to send or when draft 41300 was shown before |

Put every form you really type, and every form that must be refused, in a test of your own.

**The helpers** read environment variables, `COMPACT_CARRY_*` and `DB_SCHEMA_HINT_*`. They are listed at the top of
[`compact_carry.py`](https://github.com/natthasithp/OwnersWord/blob/main/src/ownersword/hooks/compact_carry.py) and
[`db_schema_hint.py`](https://github.com/natthasithp/OwnersWord/blob/main/src/ownersword/hooks/db_schema_hint.py).

## Limits

- **A hook that crashes does not stop Claude Code.** Let `attest` also mark the draft in your store, and let call 2 refuse a draft without that mark.
- The hook cannot see whether the owner read the draft. A draft counts as shown when `draft_id: 412` or `#412` stands in the conversation before the message.
- **A bare number is taken for a draft number only when it has 5 to 7 digits.** "sign 41300" is refused for draft 41200, unless that draft shows 41300. "send 413" is
  accepted for draft 412 if no draft 413 was shown before. "send draft 413" and "send #413" are refused.
- **A draft that states no amount cannot be compared**, so an order that names one stands.
- It knows only the words you give it. `english_words.py` is a small made-up set, not a finished one.
- It does not store drafts, run actions or check what the draft says.

## Upgrading

0.7.0 replaces the gate of 0.6: `ownersword.send_gate`, `ownersword.bridge` and `ownersword.words` are gone, and the hook is a function you call, not a program. If
you use those, stay on 0.6.1 (`pip install "ownersword==0.6.1"`). The helpers stay.

## Releases

A new version is published as a trial first, with a number that ends in `rc1`. pip gives you a trial only when you ask for it, by that exact number or
with `--pre`. We run the trial on our own server. If nothing breaks, the same code is published as the real version. If something does, we fix it and
publish the next trial. We started this on 29 December 2026, and 0.7.1 is the first version that went this way.

What changed in each version is in the [CHANGELOG](https://github.com/natthasithp/OwnersWord/blob/main/CHANGELOG.md).

## The Owners packages

Each one installs and works on its own.

- [OwnersAsk](https://github.com/natthasithp/OwnersAsk): hands a whole task to a cheaper model and returns one small packet
- [OwnersEdit](https://github.com/natthasithp/OwnersEdit): picks which past edits the next AI draft may see
- [OwnersFix](https://github.com/natthasithp/OwnersFix): checks a fix an AI made by itself before it goes in
- [OwnersMask](https://github.com/natthasithp/OwnersMask): turns a database dump into a copy with made-up people in it
- [OwnersNumbers](https://github.com/natthasithp/OwnersNumbers): checks that every figure in a text stands in its sources
- [OwnersRead](https://github.com/natthasithp/OwnersRead): turns books and documents into checked, searchable notes
- [OwnersSecret](https://github.com/natthasithp/OwnersSecret): hides secret values in what an AI coding agent reads back
- [OwnersTrace](https://github.com/natthasithp/OwnersTrace): counts the library functions your tests really call
- [OwnersUpdate](https://github.com/natthasithp/OwnersUpdate): updates a Docker Compose service, and rolls it back with its data when the check fails
- [OwnersWord](https://github.com/natthasithp/OwnersWord): lets an AI agent act only on an order the owner typed

MIT licensed.

## Development

```bash
pip install pytest
python3 -m pytest -q tests
```
