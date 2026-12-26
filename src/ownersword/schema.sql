-- SPDX-License-Identifier: MIT
-- Two-call send gate: one row per draft, one audit row per event. SQLite.

CREATE TABLE IF NOT EXISTS outbound_drafts (
    draft_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    tool          TEXT    NOT NULL,
    caller        TEXT    NOT NULL DEFAULT '',
    args          TEXT    NOT NULL,              -- JSON of the call-1 arguments
    args_hash     TEXT    NOT NULL,              -- sha256 of the canonical JSON (draft_id / owner_confirm removed)
    preview       TEXT    NOT NULL DEFAULT '',
    state         TEXT    NOT NULL DEFAULT 'draft',  -- draft | sending | sent | failed
    owner_confirm TEXT,
    created_at    REAL    NOT NULL,
    sent_at       REAL
);

CREATE TABLE IF NOT EXISTS audit (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_id  INTEGER,
    ts        REAL    NOT NULL,
    event     TEXT    NOT NULL,
    detail    TEXT    NOT NULL DEFAULT '',
    hash      TEXT                               -- over this row and the hash of the row before (chain.py)
);

CREATE INDEX IF NOT EXISTS audit_draft ON audit (draft_id);
