# Changelog

## 0.7.2

Security fix. For the kinds in `AMOUNT_KINDS`, an amount in the order must be an amount the draft states.

- "pay 41,300", "pay 41300", "pay 41300.00" and "pay 50 dollars" are refused for a payment of 41,500: the answer is `other_draft`. Before, only
  "pay 41300" was, and only when the draft wrote its amount with commas or two decimals.
- Every number in the order counts as an amount unless something else explains it: a draft number, a document number or its end, a date, a
  percentage, a number followed by `UNIT`, a whole number the draft shows as something else, or a count of one or two digits.
- Amounts are compared by value: 41500, 41,500 and 41,500.00 are the same. An order with two amounts fits a draft that states one of them.
- A draft that states no amount cannot be compared, and the order stands.
- New optional settings: `AMOUNTS`, a function that reads the amounts a draft states, `CURRENCY`, the words after an amount, and
  `SUM`, the words before it. Set `AMOUNTS` if your drafts show other numbers beside the amount. Without it, any number in a draft that shows money is accepted.

There is nothing you must change in your settings. If your `UNIT` holds a currency, move that word to `CURRENCY`.

## 0.7.1

Security fix. An order that names another draft by its bare number is refused for every action, not only for sending.

- "sign 41300" no longer confirms draft 41200 when draft 41300 was never shown: the answer is `other_draft`. The same for a list
  ("sign 41300,41400"), a range ("sign 41300-41302"), and a number on a line of its own under the order.
- This looks at numbers of 5 to 7 digits. One the draft shows counts for this draft: whole, or as the end of a document number.
  For sending, signing and cancelling, 41300 is not the amount 41,300; for the other actions it is.
- For the kinds in `AMOUNT_KINDS`: "pay 41300" is refused when the draft shows amounts and none of them is 41,300.
- Sending is stricter in one place: a number inside a longer one no longer counts as shown.
- "change 15000 to 16000 and send" is no longer refused because 16000 is not in the draft yet.
- New optional setting `UNIT`: "41300 kg" is a quantity, never a draft number.

There is nothing to change in your settings.

## 0.7.0

The package is now the gate the author's own company runs, not a second one beside it. This breaks 0.6 on purpose.

- New `ownersword.order`: the order rule, with your words, tool names and number formats as settings (`WORDS` lists them,
  `examples/english_words.py` shows a set).
- `ownersword.hooks.owner_typed_confirm` is now the reader of the transcript and `decide(..., attest_fn, tool_re)`. It has no
  settings in the environment and is not started by itself; the README has the hook file.
- Removed: `ownersword.send_gate`, `ownersword.bridge`, `ownersword.words`, `OWNER_CONFIRM_TOOL_RE`, `OWNER_CONFIRM_WORDS`. If you
  use them, stay on 0.6.1.
- `db_schema_hint` is unchanged; `compact_carry` logs a transcript line it cannot read.

## 0.6.1

Security fix. The word must fit the action, in the hook and in the gate's default check:

- "send" / "ส่ง" no longer confirms a payment, "sign" / "เซ็น" no longer an email, and "sign, send" no longer a cancellation. The kind
  of action is read from the tool's name. The hook's answer is `word_does_not_fit`, the gate's `confirm_rejected`.
- A tool whose name shows no kind, or two, and a recorded job (`ownersword.bridge`) take general words only: "yes", "approve",
  "do it". Before, "send it" confirmed them.
- An order that breaks off ("ok and", "ok และ") is refused, also by `word_list_check`.

Words you added in `OWNER_CONFIRM_WORDS` or `word_list_check` count for every tool, as before. Nothing else changed.

## 0.6.0

One gate and as little else as possible: the owner sees the exact draft and orders once; everything else the agent does itself.
This version breaks old names on purpose. The upgrade steps are in the README.

Changed:

- A draft lives 24 hours (`ttl_s`), before 60 minutes. There is no waiting time before a confirmation any more.
- One order may approve several waiting drafts: "send 41, 42" covers exactly those.
- Tighter, because drafts live longer: "send it" without a number covers only the one draft shown since the human's previous
  message. Before, any draft shown earlier could be confirmed with it. A number that is not this draft's is refused.
- Tighter: a confirming call that the hook cannot check (no transcript, internal error) is denied; before, it passed.
- Tighter: without a `confirm_check` the gate accepts only a plain go-ahead; before, any text.
- `owner_typed_confirm` looks into wrapper calls (`{"name", "arguments"}`) without a setting.
- "and" / "และ" may stand between draft numbers.
- The draft's row is the only record. A database error before the action comes through as an exception, nothing is executed.
- `canonical_args` returns text, before a dict.

Removed:

- Modules: `ownersword.chain`, `ownersword.trust`, and in `ownersword.hooks`: `wait_guard`, `memory_index_guard`,
  `context_handoff`, `tool_first`, `done_needs_proof`, `dead_dependency_guard`, with all their environment variables
  (`WAIT_GUARD_*`, `MEMIDX_*`, `CONTEXT_HANDOFF_*`, `TOOL_FIRST_*`, `DONE_PROOF_*`, `DEAD_DEP_*`).
- `send_gate`: `SendGate(min_age_s=, anchor=)`, `SendGate.anchor`, `.min_age_s`, `.verify_log()`, `.audit_log()`, `args_hash`,
  `SCHEMA_PATH` and the file `schema.sql` (now `SCHEMA`), the `audit` table in new files, the error codes `too_fast`,
  `log_failed`, `draft_not_as_logged` and the answer key `retry_after_s`.
- `bridge`: `Bridge(never=)`, `fingerprint`, the package key `fingerprint`, the error code `refused` (now `unknown_tool`).
- `owner_typed_confirm`: `OWNER_CONFIRM_REFUSAL_RE`, `OWNER_CONFIRM_MIN_CHARS`, `OWNER_CONFIRM_WRAPPER`, `OWNER_CONFIRM_LOG`, and
  `shown_keys` (now `shown_drafts`).
- `words`: `REFUSAL`, `refuses`, and the `pattern` argument of `whole_line`. A word that is not a known go word is refused
  anyway.

## 0.5.0

- The send gate's audit log is now hash-chained: a changed, removed, added or moved row is found, and so is a draft that was
  edited after it was logged. `python3 -m ownersword.chain verify <db>` names the first bad row (exit 0 fits, 1 does not,
  2 could not check). A chain alone does not stop somebody who rewrites the whole table: keep a hash elsewhere with
  `SendGate(..., anchor=...)` or `chain last`. The README says exactly what is and is not found.
- The gate asks the log before it executes: a used draft whose state was set back does not run twice (`draft_already_used`), and a
  draft edited after it was logged does not run (`draft_not_as_logged`, new).
- An approval and its log row are saved together or not at all. If the approval cannot be recorded nothing is executed, the
  answer is `log_failed` (before: an exception) and the draft stays valid. If only the result cannot be recorded, the
  answer is the real result plus `log_error`. A draft that cannot be recorded is `log_failed` too (before: an exception).
- `ownersword.chain.row_hash` and `check` do the same for a log in your own database.
- Upgrade: opening a database moves it over, no row is lost. Older rows are marked as from before the chain, never as proven;
  after them come one `kept_draft` row per existing draft and one `chain_started` row.
  Stop programs that still use 0.4.0 on the same file first.
- Changed: the `drafted` row's `detail` is now `<tool> record:<hash>`, before it was only the tool; `audit_log()` rows have
  two more keys, `hash` and `before_chain`.

## 0.4.0

- New `ownersword.trust`: a kind of action may go without asking after the person passed it N times in a row. One edit or
  reject closes it, a share still goes to the person, kinds on the never list never open, and every doubt asks. The
  default opens nothing, so upgrading changes no behaviour.
- `db_schema_hint`: when one command holds several `psql` calls, the hint now comes from the database of the call that
  failed, not of the first one.
- This file and SECURITY.md are new.

## 0.3.1 (2026-12-25)

- Security fix: a fragment of the person's message ("send" out of "don't send it yet") no longer confirms a draft.

Older versions: see the git tags.
