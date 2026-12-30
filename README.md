# OwnersWord

OwnersWord permits an AI agent to send, sign, pay or cancel only on an order typed by the owner.

In a two-step workflow, the agent prepares a draft and the owner authorizes it. The authorization is the weak point: a model can generate the text "send it" itself or copy it from an incoming email. OwnersWord decides
whether a typed text is an order for the given action and draft. For Claude Code, it extracts from the session transcript the text that the owner typed.

## Features

- Allowlist-based evaluation of orders: unknown words, questions, conditions and deferrals are refused
- Binding of an order to one draft, one type of action and, for payments, one of the amounts stated in the draft
- Exclusion of pasted text, quotations, tool results and messages from other agents
- Configurable vocabulary, with no built-in words
- Helper hooks for conversation compaction and database schema hints
- Standard library only

## Install

```bash
pip install ownersword
```

Python 3.10 or newer, standard library only.

| Module | What it does |
|---|---|
| `ownersword.order` | decides whether a typed text is the owner's order for a given action and draft |
| `ownersword.hooks.owner_typed_confirm` | for a Claude Code hook: extracts the text typed by the owner and the drafts shown before it |
| `ownersword.hooks.compact_carry` | helper: keeps the owner's words, edited files and commits when Claude Code compacts the conversation |
| `ownersword.hooks.db_schema_hint` | helper: shows real table and column names after a wrong guess in `psql` |

## Integration

A tool that sends, pays, signs or cancels runs in two calls. Call 1 stores a draft and returns its number and a preview. Call 2 carries `draft_id` and
`owner_confirm`, the text typed by the owner. Storage of drafts is the responsibility of the application: each draft must be executed at most once, and call 2 must be refused if
`ownersword.order.args_hash` of its arguments differs from the stored value.

## Quick start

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

In a hook, the list of messages comes from `owner_candidates`, see [the hook](#the-claude-code-hook). An empty answer is an order. The others are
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

`my_store` represents the draft table of the application:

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

## Configuration

**Vocabulary.** `ownersword.order.WORDS` lists every name and what it holds. There are no built-in words: a missing setting is an error at the start, not a
silent default. Four settings may be left out:

| Setting | What it holds |
|---|---|
| `AMOUNTS` | a function that reads the amounts a draft states. Without it, any number in a draft that shows money is accepted, and only forms like 41,500, 41500.00 or $41500 count as money: a draft that says "41500 dollars" is not compared |
| `CURRENCY` | the words after an amount, such as "dollars" |
| `SUM` | the words before an amount, such as "total" |
| `UNIT` | the words after a quantity, such as "kg": "41300 kg" is no draft number, except in an order to send or when draft 41300 was shown before |

Every phrasing in use, and every phrasing that must be refused, should be covered by a test in the application.

**The helpers** read environment variables, `COMPACT_CARRY_*` and `DB_SCHEMA_HINT_*`. They are listed at the top of
[`compact_carry.py`](https://github.com/natthasithp/OwnersWord/blob/main/src/ownersword/hooks/compact_carry.py) and
[`db_schema_hint.py`](https://github.com/natthasithp/OwnersWord/blob/main/src/ownersword/hooks/db_schema_hint.py).

## Limitations

- **A hook that crashes does not stop Claude Code.** Let `attest` also mark the draft in your store, and let call 2 refuse a draft without that mark.
- The hook cannot see whether the owner read the draft. A draft counts as shown when `draft_id: 412` or `#412` stands in the conversation before the message.
- **A bare number is taken for a draft number only when it has 5 to 7 digits.** "sign 41300" is refused for draft 41200, unless that draft shows 41300. "send 413" is
  accepted for draft 412 if no draft 413 was shown before. "send draft 413" and "send #413" are refused.
- **A draft that states no amount cannot be compared**, so an order that names one stands.
- Only configured words are recognized. `english_words.py` is a small example set and not complete.
- It does not store drafts, run actions or check what the draft says.

## Production use

On the maintainer's production system, every draft that requires an order of the owner is checked by this package. The order rule runs on the server next to the stored drafts, and the Claude Code hook runs on every confirming call. If the package
is missing or defective, the call is denied. Both [helper hooks](#helper-hooks) are in use. Vocabulary (Thai and English), tool names, number formats and the draft table are part of the surrounding system.

## Migration from 0.6

0.7.0 replaces the gate of 0.6: `ownersword.send_gate`, `ownersword.bridge` and `ownersword.words` were removed, and the hook is a function and not a program.
The removed modules remain available in 0.6.1 (`pip install "ownersword==0.6.1"`). The helper hooks are unchanged.

## Releases

Every version is first published as a release candidate, numbered `rc1` and upwards. pip installs a candidate only if the exact version or `--pre` is
specified. The candidate is deployed on the maintainer's production system. If no fault occurs, the same code is published as the final version; otherwise a
corrected candidate follows. This procedure has been in effect since 29 December 2026; 0.7.1 is the first version released under it.

Changes per version are listed in the [CHANGELOG](https://github.com/natthasithp/OwnersWord/blob/main/CHANGELOG.md).

## The Owners packages

Each one installs and works on its own.

- [OwnersAsk](https://github.com/natthasithp/OwnersAsk): delegates a task to a lower-cost model and returns one size-capped, draft-only packet
- [OwnersEdit](https://github.com/natthasithp/OwnersEdit): selects which past edits the next AI draft may use, separated by recipient
- [OwnersFix](https://github.com/natthasithp/OwnersFix): checks a fix generated by an AI agent for weakened tests and protected paths before it is merged
- [OwnersMask](https://github.com/natthasithp/OwnersMask): replaces personal data in PostgreSQL and MariaDB dumps with consistent synthetic values
- [OwnersNumbers](https://github.com/natthasithp/OwnersNumbers): verifies that every figure in a text occurs in its sources
- [OwnersRead](https://github.com/natthasithp/OwnersRead): converts books and documents into source-checked, searchable notes
- [OwnersSecret](https://github.com/natthasithp/OwnersSecret): masks secret values in the tool output of an AI coding agent
- [OwnersTrace](https://github.com/natthasithp/OwnersTrace): counts the library functions that a test run executes
- [OwnersUpdate](https://github.com/natthasithp/OwnersUpdate): updates a Docker Compose service and restores version and data when a check fails
- [OwnersWord](https://github.com/natthasithp/OwnersWord): permits agent actions only on an order typed by the owner

MIT licensed.

## Development

```bash
pip install pytest
python3 -m pytest -q tests
```
