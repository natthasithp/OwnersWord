# Changelog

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
