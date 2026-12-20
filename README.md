# OwnersWord

**Guardrails that keep AI agents from acting without the owner's own word.**

Small, self-contained pieces taken from the live system of [a real one-person company run by AI agents](https://github.com/natthasithp/Pongpetch-AI-Company-of-One),
rewritten as generic code. Each one exists because the failure it prevents actually happened. Python 3.10+,
standard library only (pytest for the tests). MIT licensed.

| Piece | What it does | Failure it prevents |
|---|---|---|
| `ownersword.hooks.wait_guard` | PreToolUse(Bash): denies polling loops that can never end and long jobs wrapped in `timeout` or run in the foreground | an agent spinning for an hour on `pgrep -f X` that matches its own command line, or killing a deploy halfway with `timeout` |
| `ownersword.hooks.compact_carry` | PreCompact saves the human's messages, edited files and commits straight from the transcript; SessionStart(compact) injects them back | context compaction losing the human's exact words and what was already done |
| `ownersword.hooks.db_schema_hint` | PostToolUse(Bash): after a psql "column / relation does not exist" error, attaches the real column names or close table names | rounds of guessing column names, sometimes wrong again |
| `ownersword.hooks.memory_index_guard` | PreToolUse(Write/Edit): keeps the auto-memory index (`MEMORY.md`) short enough to load, optionally requires frontmatter in new notes | the newest memory lines silently falling past the load limit |
| `ownersword.hooks.owner_typed_confirm` | PreToolUse(MCP): a confirming call's `owner_confirm` must be text the human typed, after the draft was shown | the model, or an injected email, writing its own "yes, send it" |
| `ownersword.send_gate` | two-call draft / confirm gate with an atomic claim and an audit table (SQLite) | a send / pay / delete tool acting on the first call, or twice |
| `ownersword.bridge` | an event-driven agent's reads run live, writes are recorded as `PENDING-n`, the whole job is approved once and replayed through the send gate | an unattended agent acting on a misread message, or the human drowning in one prompt per call |

## Install

```bash
pip install ownersword
```

No runtime dependencies. The hooks are plain scripts: wire them with `python3 -m ownersword.hooks.<name>`
using the Python the package is installed in, or point Claude Code at the file path inside the installed
package (`python3 -c "import ownersword.hooks, os; print(os.path.dirname(ownersword.hooks.__file__))"`).

## Hooks

Every hook reads the hook JSON on stdin and prints either nothing or one JSON object:

- PreToolUse deny: `{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "..."}}`
- PostToolUse / PostToolUseFailure / SessionStart context: `{"hookSpecificOutput": {"hookEventName": "<event>", "additionalContext": "..."}}`

They fail open: any internal error exits 0 with no output, so a broken hook never blocks work. Nothing is
logged unless you set the hook's `*_LOG` variable to a file path. The decision logic of each hook is a
pure function (`check`, `decide`, `build_hint`, `facts`) so it can be tested without Claude Code.

### Wiring (`.claude/settings.json`)

```json
{
  "hooks": {
    "PreToolUse": [
      {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 -m ownersword.hooks.wait_guard"}]},
      {"matcher": "Write|Edit|MultiEdit", "hooks": [{"type": "command", "command": "python3 -m ownersword.hooks.memory_index_guard"}]},
      {"matcher": "mcp__.*", "hooks": [{"type": "command", "command": "python3 -m ownersword.hooks.owner_typed_confirm"}]}
    ],
    "PostToolUse": [
      {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 -m ownersword.hooks.db_schema_hint"}]}
    ],
    "PostToolUseFailure": [
      {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 -m ownersword.hooks.db_schema_hint"}]}
    ],
    "PreCompact": [
      {"hooks": [{"type": "command", "command": "python3 -m ownersword.hooks.compact_carry --save"}]}
    ],
    "SessionStart": [
      {"matcher": "compact", "hooks": [{"type": "command", "command": "python3 -m ownersword.hooks.compact_carry --inject"}]}
    ]
  }
}
```

### Settings (environment variables)

| Hook | Variables (defaults) |
|---|---|
| wait_guard | `WAIT_GUARD_LONG_JOB` (`deploy\.sh`) regex of long jobs · `WAIT_GUARD_SAFE_ARGS` (`--help,--check,--dry-run`) args that make a long job short · `WAIT_GUARD_FOREGROUND` (`0` allows a foreground long job) · `WAIT_GUARD_LOCK_RE` (`\.lock\b`) · `WAIT_GUARD_LOG` |
| compact_carry | `COMPACT_CARRY_DIR` (`~/.claude/compact-carry`) · `COMPACT_CARRY_KEEP_DAYS` (14) · `COMPACT_CARRY_REF_RE` optional regex of references worth carrying (ticket keys, for example) · `COMPACT_CARRY_LOG` |
| db_schema_hint | `DB_SCHEMA_HINT_TIMEOUT` (6 s) · `DB_SCHEMA_HINT_LOG` |
| memory_index_guard | `MEMIDX_INDEX_NAME` (`MEMORY.md`) · `MEMIDX_PARENT_DIR` (`memory`) · `MEMIDX_LINE_MAX` (180) · `MEMIDX_BYTES_MAX` (23000) · `MEMIDX_LINES_MAX` (190) · `MEMIDX_NOTES_DIR` + `MEMIDX_REQUIRE_KEY` + `MEMIDX_REQUIRE_VALUES` (off) · `MEMIDX_LOG` |
| owner_typed_confirm | `OWNER_CONFIRM_TOOL_RE` (`^mcp__.+__.+$`) · `OWNER_CONFIRM_RECENT` (3) · `OWNER_CONFIRM_WRAPPER` (off) · `OWNER_CONFIRM_MIN_CHARS` (2) · `OWNER_CONFIRM_LOG` |

Notes:

- **wait_guard** teaches the wait that works: start the long job in the background writing its exit code
  to a flag file, then poll in the foreground with `until [ -f /tmp/<name>.done ]; do sleep 15; done`.
- **compact_carry** uses no model. It keeps prompts whose transcript entry is `type: user` with
  `origin.kind: human`, and skips tool results, meta entries and subagent (sidechain) entries. Notes are
  written per session id with mode 600 and pruned after the keep window.
- **db_schema_hint** reconnects with the failed command's own `-h -p -U -d` flags (and an optional
  `docker exec <container>` prefix). Table names reach SQL only as psql variables (`-v v=name`, `:'v'`),
  after a strict identifier check; nothing from the command is pasted into SQL.
- **memory_index_guard** judges only lines an edit adds; existing lines are never re-judged, and an edit
  that shrinks the file always passes.
- **owner_typed_confirm** is a second lock behind a send gate, not a replacement: a missing transcript
  fails open. Tool results never count as human text, even when they contain the confirm word.

## Send gate

```python
from ownersword.send_gate import SendGate, word_list_check

gate = SendGate("outbound.db", ttl_s=3600, min_age_s=10, confirm_check=word_list_check(["send", "yes"]))
send_email = gate.gated("send_email",
                        preview_fn=lambda a: "To: %s\nSubject: %s\n\n%s" % (a["to"], a["subject"], a["body"]),
                        action_fn=lambda a: mailer.send(**a))

r = send_email(to="buyer@example.org", subject="Quote", body="...")          # call 1: nothing sent
# show r["preview"] to the human; they answer "yes, send it"
send_email(to="buyer@example.org", subject="Quote", body="...",
           draft_id=r["draft_id"], owner_confirm="yes, send it")              # call 2: sends once
```

Call 2 is refused with a code when the draft is unknown, belongs to another tool, was already used or
failed, is older than the TTL, when the arguments changed, `owner_confirm` is empty, the confirm came too
fast after the draft (the draft stays valid), or `confirm_check` says no. Exactly one caller can claim a
draft (`UPDATE ... WHERE state = 'draft'`). Every event goes to the `audit` table. Schema: `schema.sql`.

## Record and replay

```python
from ownersword.bridge import Bridge, submit, approve

b = Bridge(read_tools={"find_customer": crm.find}, write_tools={"create_order", "send_email"},
           never={"delete_customer", "transfer_money"})
b.call("find_customer", {"name": "ACME"})                     # runs live
b.call("create_order", {"customer": "C-7", "qty": 10})        # recorded -> "PENDING-1"
b.call("send_email", {"to": "buyer@example.org", "order": "PENDING-1"})   # recorded -> "PENDING-2"

pkg = b.package("New order from ACME")
r = submit(gate, pkg)                                         # one draft, one preview for the human
approve(gate, pkg, r["draft_id"], "yes, send it",
        executors={"create_order": orders.create, "send_email": mailer.send})
# create_order runs, its result id replaces PENDING-1, then send_email runs
```

## How this differs from human-gate

[human-gate](https://pypi.org/project/human-gate/) is a separate project with a related goal. It is a
standalone approval desk: the agent files a request, a person clicks Approve or Deny on a private local web
page whose token the agent never sees, unanswered requests are denied on timeout, and the audit log is
hash-chained. If you want an out-of-band button and a tamper-evident log, use it; OwnersWord has neither (its
audit is a plain SQLite table).

OwnersWord takes a different route and covers more ground:

- **The confirmation is the owner's own typed words**, read from the conversation transcript
  (`owner_typed_confirm`), not a button. Tool results never count, even when they contain the confirm word, so
  an injected email cannot say "yes" for the owner.
- **The confirmation is bound to the exact action**: the draft stores a hash of the arguments, and the
  confirming call is refused if anything changed. Each draft can be used once, expires after a TTL, and cannot
  be confirmed faster than a minimum gap after it was shown.
- **Whole jobs, approved once**: record-and-replay lets an unattended agent read live, record its writes, and
  put one package in front of the owner instead of one prompt per call.
- **Four more guard hooks** for everyday agent work: waiting on long jobs correctly, carrying the human's words
  across context compaction, fixing database column guesses, and keeping the memory index loadable.

## Tests

```bash
pip install pytest
python3 -m pytest -q tests   # runs from a plain checkout; src/ is put on sys.path by tests/conftest.py
```
