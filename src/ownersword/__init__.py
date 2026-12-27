# SPDX-License-Identifier: MIT
"""OwnersWord: the owner sees the exact draft and orders once, in their own typed words. Everything else the agent does itself.

Modules:
    ownersword.send_gate                    two-call draft / confirm gate (SQLite)
    ownersword.hooks.owner_typed_confirm    the order must be typed by the human, for that draft (Claude Code hook)
    ownersword.bridge                       a whole job recorded, shown as one draft, replayed after one order
    ownersword.hooks.compact_carry          helper: keeps the human's words across context compaction
    ownersword.hooks.db_schema_hint         helper: real table and column names after a wrong guess
"""

__version__ = "0.6.0"
