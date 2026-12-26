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
| `ownersword.hooks.owner_typed_confirm` | PreToolUse(MCP): a confirming call's `owner_confirm` must be a whole line of the human's latest typed message, with no refusal or question in it, after the draft was shown | the model, or an injected email, writing its own "yes, send it" |
| `ownersword.hooks.context_handoff` | UserPromptSubmit: reads the context size from the transcript; past a threshold it tells the agent to write a hand-off note and suggest a fresh session (optionally writes the note skeleton) | a long session silently degrading, or being compacted mid-task with nothing written down for the next one |
| `ownersword.hooks.tool_first` | PreToolUse(Bash/Write): your own route file maps a job (regex) to the installed tool that already does it; an ad-hoc script for that job is denied unless it states why the tool fails | an agent rewriting in fifty lines of code what an installed tool does properly, and getting it subtly wrong |
| `ownersword.hooks.done_needs_proof` | Stop: blocks the stop once when the final message claims "done / fixed / tests pass" after code changed in that turn but nothing was run to check it | "it should work now" reported as done, with no test, build or request ever run |
| `ownersword.hooks.dead_dependency_guard` | PreToolUse(Bash/Write/Edit): a list of retired hosts, imports and commands; new code or commands that bring one back are denied with what to use instead | a retired service, library or CLI quietly coming back because an old example or memory still mentions it |
| `ownersword.send_gate` | two-call draft / confirm gate with an atomic claim and a hash-chained audit log (SQLite) | a send / pay / delete tool acting on the first call, or twice |
| `ownersword.chain` | verifies that audit log: names the first row that was changed, removed, added or moved; `row_hash` and `check` do the same for a log in your own database | an old approval quietly rewritten, by the agent or anybody else |
| `ownersword.bridge` | an event-driven agent's reads run live, writes are recorded as `PENDING-n`, the whole job is approved once and replayed through the send gate | an unattended agent acting on a misread message, or the human drowning in one prompt per call |
| `ownersword.trust` | one kind of action may go alone after the person passed it N times in a row; one correction closes it, a share still goes to the person, any doubt asks | a gate that asks about everything until nobody reads it, or an "always allow" switch that never closes again |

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
- Stop block (done_needs_proof): `{"decision": "block", "reason": "..."}`
- PostToolUse / PostToolUseFailure / SessionStart / UserPromptSubmit context: `{"hookSpecificOutput": {"hookEventName": "<event>", "additionalContext": "..."}}`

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
      {"matcher": "mcp__.*", "hooks": [{"type": "command", "command": "python3 -m ownersword.hooks.owner_typed_confirm"}]},
      {"matcher": "Bash|Write", "hooks": [{"type": "command", "command": "python3 -m ownersword.hooks.tool_first"}]},
      {"matcher": "Bash|Write|Edit|MultiEdit|NotebookEdit", "hooks": [{"type": "command", "command": "python3 -m ownersword.hooks.dead_dependency_guard"}]}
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
    ],
    "UserPromptSubmit": [
      {"hooks": [{"type": "command", "command": "python3 -m ownersword.hooks.context_handoff"}]}
    ],
    "Stop": [
      {"hooks": [{"type": "command", "command": "python3 -m ownersword.hooks.done_needs_proof"}]}
    ]
  }
}
```

### Settings (environment variables)

| Hook | Variables (defaults) |
|---|---|
| wait_guard | `WAIT_GUARD_LONG_JOB` (`deploy\.sh`) regex of long jobs · `WAIT_GUARD_SAFE_ARGS` (`--help,--check,--dry-run`) args that make a long job short · `WAIT_GUARD_FOREGROUND` (`0` allows a foreground long job) · `WAIT_GUARD_LOCK_RE` (`\.lock\b`) · `WAIT_GUARD_LOG` |
| compact_carry | `COMPACT_CARRY_DIR` (`~/.claude/compact-carry`) · `COMPACT_CARRY_KEEP_DAYS` (14) · `COMPACT_CARRY_REF_RE` optional regex of references worth carrying (ticket keys, for example) · `COMPACT_CARRY_REF_TOOLS` (off) `tool:argument` list, e.g. `get_task:task_id` · `COMPACT_CARRY_COUNT_RE` + `COMPACT_CARRY_COUNT_LABEL` (off) count matching commands · `COMPACT_CARRY_PROMPT_CHARS` (400) longest part of one message that is kept · `COMPACT_CARRY_LOG` |
| db_schema_hint | `DB_SCHEMA_HINT_TIMEOUT` (6 s) · `DB_SCHEMA_HINT_CONTAINER` / `_USER` / `_DBNAME` (off) used when the command does not say · `DB_SCHEMA_HINT_CATALOG_USER` (off) role that reads the catalogue · `DB_SCHEMA_HINT_ALL_DBS` (`0`) look in the other databases too · `DB_SCHEMA_HINT_NOT_FOUND` extra sentence · `DB_SCHEMA_HINT_LOG` |
| memory_index_guard | `MEMIDX_INDEX_NAME` (`MEMORY.md`) · `MEMIDX_PARENT_DIR` (`memory`) · `MEMIDX_LINE_MAX` (180) · `MEMIDX_BYTES_MAX` (23000) · `MEMIDX_LINES_MAX` (190) · `MEMIDX_NOTES_DIR` + `MEMIDX_REQUIRE_KEY` + `MEMIDX_REQUIRE_VALUES` (off) · `MEMIDX_REQUIRE_HINT` · `MEMIDX_DENY_LINK_RE` + `MEMIDX_DENY_LINK_HINT` (off) links that belong elsewhere · `MEMIDX_LOG` |
| owner_typed_confirm | `OWNER_CONFIRM_TOOL_RE` (`^mcp__.+__.+$`) · `OWNER_CONFIRM_WORDS` (extra go words, none) · `OWNER_CONFIRM_REFUSAL_RE` (none) your own refusal words, added to the built-in English and Thai list · `OWNER_CONFIRM_WRAPPER` (off) · `OWNER_CONFIRM_MIN_CHARS` (2) · `OWNER_CONFIRM_LOG` |
| context_handoff | `CONTEXT_HANDOFF_AT` (150000 tokens) · `CONTEXT_HANDOFF_NOTE_DIR` (off: no note file) · `CONTEXT_HANDOFF_ADVICE` (built-in text; `{tokens}`, `{tokens_k}` and `{note}` are filled in) · `CONTEXT_HANDOFF_REPEAT` + `CONTEXT_HANDOFF_STATE_DIR` (off: every prompt) advise once, then only after this many more tokens · `CONTEXT_HANDOFF_LOG` |
| tool_first | `TOOL_FIRST_RULES` (off: nothing is denied) path to the route file · `TOOL_FIRST_MARKER` (`tool-first:`) · `TOOL_FIRST_WRITE_EXT` (`.py,.sh,.js,.ts,.rb,.pl`) · `TOOL_FIRST_LOG` |
| done_needs_proof | `DONE_PROOF_CLAIM_RE` · `DONE_PROOF_CHECK_RE` (built-in regexes; an invalid one falls back to the default) · `DONE_PROOF_CHECK_TOOLS` (off) comma list of tool names that count as a check · `DONE_PROOF_REQUIRE_CHANGE` (`1`: only judge turns that edited files) · `DONE_PROOF_LOG` |
| dead_dependency_guard | `DEAD_DEP_CONFIG` (off: nothing is denied) path to the retired list · `DEAD_DEP_SKIP_PATHS` (`\.(md\|rst\|txt)$`) files never judged · `DEAD_DEP_LOG` |

Notes:

- **wait_guard** teaches the wait that works: start the long job in the background writing its exit code
  to a flag file, then poll in the foreground with `until [ -f /tmp/<name>.done ]; do sleep 15; done`.
- **compact_carry** uses no model. It keeps prompts whose transcript entry is `type: user` with
  `origin.kind: human`, and skips tool results, meta entries and subagent (sidechain) entries. Notes are
  written per session id with mode 600 and pruned after the keep window.
- **db_schema_hint** reconnects with the failed command's own `-h -p -U -d` flags (and an optional
  `docker exec <container>` prefix). When one command holds several `psql` calls, the call with the wrong name decides
  (since 0.4.0; before, always the first one). Table names reach SQL only as psql variables (`-v v=name`, `:'v'`),
  after a strict identifier check; nothing from the command is pasted into SQL.
- **memory_index_guard** judges only lines an edit adds; existing lines are never re-judged, and an edit
  that shrinks the file always passes.
- **context_handoff** never blocks a prompt. It counts the newest main-thread assistant turn's input, cache-read
  and cache-creation tokens, so the number is what the model actually saw. The note skeleton is written once per
  session and never overwritten; the agent fills in what is done, what is left and what is waiting.
- **tool_first** reads routes like this (`why` names the job in the deny message, `unless` lets a call through when it already
  uses the tool, `tools` limits a route to `Bash` or `Write`):

  ```json
  [
    {"pattern": "from PIL import ImageDraw", "use": "your-image-cli", "why": "drawing text on images", "unless": "your-image-cli"},
    {"pattern": "\\bpypdf\\b.*(merge|split)|PdfWriter", "use": "qpdf", "why": "merging or splitting PDFs", "tools": ["Bash", "Write"]}
  ]
  ```

  A script can still pass by carrying the marker with a reason, e.g. `# tool-first: qpdf cannot rotate single
  annotations`. Only script files (`TOOL_FIRST_WRITE_EXT`) are judged on Write.
- **done_needs_proof** looks only at the current turn (entries after the last human prompt). It blocks at most once
  per stop (`stop_hook_active` lets the second stop through), so it asks for proof and cannot trap the agent. A
  negated claim ("not done yet") or an honest note ("untested", "didn't run the tests") is not a done claim.
- **dead_dependency_guard** reads a retired list like this:

  ```json
  {"retired": [
    {"host": "old-push.example.com", "instead": "the new notifier", "note": "retired in March"},
    {"import": "oldsdk", "instead": "newsdk"},
    {"command": "oldctl", "instead": "newctl"},
    {"pattern": "OLD_SERVICE_TOKEN", "instead": "the vault entry"}
  ]}
  ```

  A `host` matches that exact name only, not its subdomains (`api.old-push.example.com` needs its own entry,
  or a `pattern`), so a longer, unrelated domain is never caught by mistake.
  Comment lines are ignored, docs (`DEAD_DEP_SKIP_PATHS`) and the config file itself are never judged, and an Edit
  whose old text already held the match passes, so existing code can still be cleaned up.
- **owner_typed_confirm** is a second lock behind a send gate, not a replacement: a missing transcript
  fails open. Tool results never count as human text, even when they contain the confirm word.
  **Changed in 0.3.1 (security fix, upgrade):** up to 0.3.0 a fragment was enough, so "send" quoted out of
  "don't send it yet" or "did you send it?" confirmed a draft, and `word_list_check` accepted any text that
  contained a word. Now the quote must be a whole line
  of the latest typed message, and every line of that message may hold only go words, numbers and fillers. "send it
  tomorrow", "send it" followed by "change the price", and "cancel it" are refused: the agent asks again. Put a go-ahead in a
  message of its own (even "thanks" on the next line is asked again); `OWNER_CONFIRM_WORDS` adds your own words. Text pasted without the app's paste marks looks typed, so
  a pasted line that is nothing but "send it" still counts. `word_list_check(words, also=())` accepts only its words plus
  fillers ("please", "it", a number, but nothing that looks like a clock time, so "pay 12.50" is asked again); a listed word that is itself a refusal ("hold") never matches. The hook now needs the
  installed package: a copied single file refuses every confirmation. `OWNER_CONFIRM_RECENT` is gone.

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
failed, is older than the TTL, is not the one that was logged, when the arguments changed, `owner_confirm` is empty, the confirm came too
fast after the draft (the draft stays valid), or `confirm_check` says no. Exactly one caller can claim a
draft (`UPDATE ... WHERE state = 'draft'`). Every event goes to the `audit` table. Schema: `schema.sql`.

## The approval log: what it proves, and what it does not

**The limit first.** Each row of the `audit` table carries a hash over its content and the row before it. That finds an
edit. It does not stop somebody who can rewrite the **whole** table: they can compute every hash again, and it fits. And
when the **newest** rows are cut off, together with SQLite's own row counter, the shorter log fits too. Both show only
against a copy of a hash kept **somewhere else**, where whoever can write the log cannot write. That copy is the *anchor*.
Without one, a log that fits means "nobody edited it carelessly", not "nobody edited it".

```bash
python3 -m ownersword.chain verify outbound.db                        # exit 0 fits, 1 does not, 2 could not check
python3 -m ownersword.chain verify outbound.db --anchor anchors.txt   # also against the anchor
python3 -m ownersword.chain last outbound.db                          # "ID HASH" of the newest row, to keep elsewhere
```

```python
gate = SendGate("outbound.db", anchor="/mnt/other-machine/anchors.txt")   # optional: one line is added per event
gate = SendGate("outbound.db", anchor=lambda row_id, mark: post(row_id, mark))   # or your own function

report = gate.verify_log()          # or ownersword.chain.verify("outbound.db", anchors)
if not report:
    print(report.bad_id, report.reason)     # the first row that does not fit
```

An anchor file next to the database, writable by the same user, proves little. Put it on another machine, make it
append-only (`chattr +a`), or mail yourself the `last` line now and then. Rows newer than the newest anchor are counted in the answer:
if those were cut off, nothing would show it.

What is found without an anchor, as long as the hashes were not computed again: a changed field, a deleted row, two rows swapped, a row
added in the middle or without the log, the newest rows deleted (unless SQLite's counter was lowered too), and a draft that is
not what the log says: its tool, caller, arguments, preview, times, state or confirming words. A draft you deleted yourself
(`outbound_drafts`) is no error; its log rows stay.

The gate also asks the log before it executes. A used draft whose state was set back is `draft_already_used`, and a draft
that was edited after it was logged is `draft_not_as_logged`: make a new one.

**When the log cannot be written** (disk full, database locked for more than 10 seconds):

| When | What happens |
|---|---|
| recording the draft | there is no draft and nothing is executed: `log_failed` |
| recording the approval | **nothing is executed**: `log_failed`, and the draft stays valid, so the same words confirm it again |
| recording a refusal | it stays a refusal, with `log_error` in the answer |
| recording the result, after the action ran | the answer is the real result, with `log_error`; the draft stays `sending` and can never run twice |
| writing the anchor | the approval goes on, a warning is logged, and the next anchor covers the missed row |

The approval and its log row are one transaction, so a crash leaves both or neither. A `claimed` row with no `sent` or `failed` after
it means the program died while the action ran: look whether it happened before you draft it again. A log that is already
damaged does not stop new drafts and approvals; run `verify` on a schedule and look at the exit code. Damage is never cleared: once you
know what happened, move the database file aside (keep it) and start a new one. The one kind of damage that does stop approvals is a planted
highest row number, because no further row can be written: `log_failed`, and the same way out.

**Moving from 0.4.0 or older:** opening the database once with 0.5.0 adds the chain. No row is lost. Rows from before are marked
`before-chain:` and counted apart: they are **not proven**, only unchanged since that moment. After them the upgrade adds one `kept_draft` row
per existing draft (how it looked at that moment) and one `chain_started` row. Stop every program that
still uses the older version first: a row it writes later has no hash and is reported, and a draft it makes cannot be approved.

For a log in another database: `row_hash(before, row_id, fields)` when you add a row, reading the row before and adding the new one
under one exclusive lock, and `check(rows, anchors)` to verify. Number the rows 1, 2, 3 ... without a gap: a gap is a missing row.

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

## Earned trust

A gate that asks about everything teaches people to click yes without reading. `ownersword.trust` lets one kind of
action go alone once the person has passed it unchanged N times in a row, and takes that back at the first correction.

```python
from ownersword.trust import Rule, SqliteStore, Trust

trust = Trust(SqliteStore("trust.db"),
              kinds={"tag_photo": Rule(clean_in_a_row=8)},          # a kind that is not listed always asks
              never=["*pay*", "*sign*", "*delete*"])                # never opens, whatever the count

answer = trust.decide("tag_photo", "photo-17")
if answer:                                     # true only when this one may go alone
    tag(photo)
else:
    ask_the_person(photo, why=answer.reason)   # "5 of 8 clean decisions in a row"

# in the code that handles the person's own answer, never as a tool the agent can call:
trust.record("tag_photo", "photo-17", "clean", owner_words="yes")   # or "edited" / "rejected"
```

**The default opens nothing**, and `Rule` has no default for N. **Put payments, signing and deletion on the never
list**: `Trust` refuses to start with kinds but without one. Patterns match the name you give a kind, not what it does.

| Setting (`Rule`) | Default | Meaning |
|---|---|---|
| `clean_in_a_row` | none | clean decisions in a row that open the kind |
| `sample_every` | 6 | 1 in this many still goes to the person; it keeps asking until they decide one |
| `max_age_days` | 45 | trust lapses when the person passed none for this long |
| `same_moment_s` | 30 | yeses closer together than this count as one decision |
| `was` | none | earlier names of the kind; its closings and used references come along |

| What happens | Answer |
|---|---|
| the person edits or rejects one, also one that already went alone | closed at once, count back to zero |
| `trust.revoke("tag_photo")`, or `trust.revoke()` for everything | closed until `resume("tag_photo", owner_words)`, or `resume(owner_words=...)` for everything, then from zero |
| the same reference is decided twice | counted once, ever; the same item never goes alone twice |
| unknown kind, new name for a kind, clock moved back | ask |
| a log entry deleted, changed or out of order, storage down or locked | ask |
| the words are not a plain go-ahead ("yes, but change the date") | `TrustError`, nothing recorded |

`history(kind)` returns the log; every action that went alone is written there with its reason **before** you get the
yes. `status(kind)` is for a screen. For a button instead of typed words, pass `confirm_check`. For your own storage,
write two methods (`read`, `append`) and run `ownersword.trust.check_store` on it in your tests.

What it does not do:

- **It counts decisions, it does not judge them.** N good photo tags say nothing about a harder one: keep kinds narrow.
- **It trusts the code that calls `record()`.** An agent that can call it, or write the file, can earn trust for itself.
  `key=` makes a rewritten log visible to anyone without the key; an older copy of the whole file put back is not noticed.
- **A yes can still be overtaken** by a `revoke()` that arrives a moment later, while the action is already running.
- A damaged log stays shut: start a new file, everything earns trust again from zero. After a clock that jumped ahead,
  everything asks until a decision is recorded at the right time, and that kind earns trust again from zero.
- **A rename goes one way.** `was` carries the log from the old name to the new one. If you go
  back to the old name, list the new one in its `was`, or corrections made in between are not seen.
- An item held back as a sample may go alone when it is asked again after the person passed another one.
- The whole log is read for each answer. That is fine for thousands of decisions, not for millions.

[actiongraph-ai](https://pypi.org/project/actiongraph-ai/) also gives autonomy after good outcomes. This one is tied to
the person's own decisions, with a never list and a share that keeps going to them.

## How this differs from human-gate

[human-gate](https://pypi.org/project/human-gate/) is a separate project with a related goal. It is a
standalone approval desk: the agent files a request, a person clicks Approve or Deny on a private local web
page whose token the agent never sees, unanswered requests are denied on timeout, and the audit log is
hash-chained. If you want an out-of-band button, use it; OwnersWord has none. The idea of a hash-chained approval log
comes from human-gate; since 0.5.0 the send gate has one too (own code, see "The approval log" above for its limits).

OwnersWord takes a different route and covers more ground:

- **The confirmation is the owner's own typed words**, read from the conversation transcript
  (`owner_typed_confirm`), not a button. Tool results never count, even when they contain the confirm word, so
  an injected email cannot say "yes" for the owner.
- **The confirmation is bound to the exact action**: the draft stores a hash of the arguments, and the
  confirming call is refused if anything changed. Each draft can be used once, expires after a TTL, and cannot
  be confirmed faster than a minimum gap after it was shown.
- **Whole jobs, approved once**: record-and-replay lets an unattended agent read live, record its writes, and
  put one package in front of the owner instead of one prompt per call.
- **Eight more guard hooks** for everyday agent work: waiting on long jobs correctly, carrying the human's words
  across context compaction, fixing database column guesses, keeping the memory index loadable, handing off before
  the context runs out, using the installed tool before writing code, asking for proof before "done", and keeping
  retired dependencies retired.

## Tests

```bash
pip install pytest
python3 -m pytest -q tests   # runs from a plain checkout; src/ is put on sys.path by tests/conftest.py
```
