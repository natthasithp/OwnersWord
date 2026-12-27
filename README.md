# OwnersWord

**One gate for AI agents: the owner sees the exact draft and orders once, in their own typed words. Everything else the
agent decides and does by itself.**

Generic pieces taken from the live system of a one-person company run by AI agents. Python 3.10+, standard library only,
MIT licensed.

| Piece | What it does | Harm it prevents |
|---|---|---|
| `ownersword.send_gate` | call 1 stores a draft, call 2 runs exactly that draft, once | a message or money going out without the owner's order, changed after it, or twice |
| `ownersword.hooks.owner_typed_confirm` | Claude Code hook: the order must be the human's own typed message, for that draft | the model, a script or an injected email writing its own "yes, send it" |
| `ownersword.bridge` | records a whole job, shows it as one draft, replays it after one order | an unattended agent acting on a misread message |
| `ownersword.hooks.compact_carry` | helper, blocks nothing: keeps the human's words, edited files and commits across context compaction | |
| `ownersword.hooks.db_schema_hint` | helper, blocks nothing: real table and column names after a wrong guess in `psql` | |

## Install

```bash
pip install ownersword
```

For Claude Code, add the one hook that matters to `.claude/settings.json`:

```json
{
  "hooks": {
    "PreToolUse": [
      {"matcher": "mcp__.*", "hooks": [{"type": "command", "command": "python3 -m ownersword.hooks.owner_typed_confirm"}]}
    ]
  }
}
```

Check that it runs with the same `python3`. This must print a `deny`; if the hook cannot start at all, Claude Code goes on
without it:

```bash
echo '{"tool_name": "mcp__x__send", "tool_input": {"draft_id": 1}}' | python3 -m ownersword.hooks.owner_typed_confirm
```

## Send gate

```python
from ownersword.send_gate import SendGate

gate = SendGate("outbound.db")                       # a draft lives 24 hours (ttl_s)
send_email = gate.gated("send_email",
                        preview_fn=lambda a: "To: %s\nSubject: %s\n\n%s" % (a["to"], a["subject"], a["body"]),
                        action_fn=lambda a: mailer.send(**a))

r = send_email(to="buyer@example.org", subject="Quote", body="...")          # call 1: nothing sent
# show r["preview"] and r["draft_id"] to the human; they type "yes, send it"
send_email(to="buyer@example.org", subject="Quote", body="...",
           draft_id=r["draft_id"], owner_confirm="yes, send it")              # call 2: sends once
```

Changed text needs a new draft. Call 2 is refused with a code when the draft is unknown, belongs to another tool, was used
or failed, is older than `ttl_s`, when an argument changed, or when `owner_confirm` is not a plain go-ahead
that fits the tool. Your own words: `confirm_check=word_list_check(["ship"])` (these fit every tool), or any function that returns `True` or `(False, "why")`.

The row in `outbound_drafts` is the record: what, when, the words, how it ended. A row that stays `sending` means the program
died, or could not save the result, while the action ran: look whether it happened before you draft it again.

**The gate cannot know who wrote `owner_confirm`.** In Claude Code the hook checks that. Elsewhere, take the words from the
human in your own code, never from the agent. Keep the mail or bank password where the agent's shell cannot read it, and the
database file where it cannot write: a gate does not stop somebody who can walk around it.

## What counts as the owner's order

- It is the human's **latest typed message**, and every line of it holds only go words ("send", "approve", "yes", "ส่ง" ...),
  numbers and fillers. "send it tomorrow", "don't send it" and "did you send it?" are not orders. Tool results, pasted
  blocks, quoted lines and subagents never count.
- **The word fits the action.** "send" / "ส่ง" confirms only a tool that sends, "pay" / "จ่าย" only one that pays, "sign" / "เซ็น"
  only one that signs. The kind is read from words in the tool's name (`send_email`, `record_payment`, `sign_contract`). A tool
  whose name shows no kind, or two (`cancel_payment`), takes general words only. One message orders one kind of action.
- **General words fit any draft:** "yes", "ok", "approve", "approved", "confirm", "confirmed", "go ahead", "do it", 👍, "อนุมัติ",
  "ยืนยัน", "โอเค", "ตกลง". That is the whole list, on purpose: any other word means the agent asks again. An order that breaks off
  ("ok and") is refused.
- **Add your own words** in `OWNER_CONFIRM_WORDS`, for example `ship,release`. They then count for every tool, also "send" or
  "cancel" if you add those.
- **"send it"** covers the one draft shown since the human's previous message. If several were shown, or none, the
  agent must ask for the number, or show the draft again. So a "yes" to something else never sends yesterday's draft.
- **"send 41, 42, 45"** approves several waiting drafts in one order: exactly those, each shown before. The agent then
  makes one confirming call per draft with the same words. A number that is not a draft number is refused.
- A confirming call that cannot be checked (no transcript, an internal error) is denied. Drafts and all other tools go on.

A draft counts as shown when `draft_id: 41` (or the JSON `"draft_id": 41`) stands in a tool result or in the agent's text.
The hook cannot see whether the human read it. Draft numbers should be unique: let all tools share one gate file.

| Variable | Default | Meaning |
|---|---|---|
| `OWNER_CONFIRM_TOOL_RE` | `^mcp__.+__.+$` | tools to check |
| `OWNER_CONFIRM_WORDS` | none | your own go words, comma separated; they count for every tool |

A tool that calls another one (`{"name": ..., "arguments": {...}}`) is judged by the inner call.

## A whole job, one order

```python
from ownersword.bridge import Bridge, submit, approve

b = Bridge(read_tools={"find_customer": crm.find}, write_tools={"create_order", "send_email"})
b.call("find_customer", {"name": "ACME"})                                 # runs live
b.call("create_order", {"customer": "C-7", "qty": 10})                    # recorded -> "PENDING-1"
b.call("send_email", {"to": "buyer@example.org", "order": "PENDING-1"})   # recorded -> "PENDING-2"

pkg = b.package("New order from ACME")
r = submit(gate, pkg)                                         # one draft, one preview for the human
approve(gate, pkg, r["draft_id"], "yes, do it",
        executors={"create_order": orders.create, "send_email": mailer.send})
# create_order runs, its result id replaces PENDING-1, then send_email runs
```

A tool that is in neither list is refused. A job is more than one action, so it takes a general word ("yes", "approve"), not "send".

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

## Upgrading from 0.5.0

1. Remove the hooks that are gone from `.claude/settings.json` **first**: wait_guard, memory_index_guard, context_handoff,
   tool_first, done_needs_proof, dead_dependency_guard. A hook that no longer exists prints an error on every call.
2. Drop `min_age_s=` and `anchor=` from `SendGate(...)`, and `never=` from `Bridge(...)`.
3. Drafts now live 24 hours; pass `ttl_s=3600` for the old hour.
4. When several drafts wait, or the draft was shown before an earlier message, the human names the number: "send 42".
5. A database made by an older version opens as it is. Its `audit` table is left alone and gets no new rows.

The full list of removed names is in [CHANGELOG.md](CHANGELOG.md). If you need the hash-chained log or earned trust, stay on 0.5.0.

## Related

[human-gate](https://pypi.org/project/human-gate/) is a separate project: an approval page with buttons, outside the chat, and
a hash-chained log. Use it if you want a button; here the order is the owner's own typed words.

## Tests

```bash
pip install pytest
python3 -m pytest -q tests
```
