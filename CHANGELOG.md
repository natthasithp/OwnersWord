# Changelog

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
