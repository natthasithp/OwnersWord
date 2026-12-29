# SPDX-License-Identifier: MIT
"""OwnersWord: the owner sees the exact draft and orders once, in their own typed words. Everything else the agent does itself.

Modules:
    ownersword.order                        is this typed text the owner's order for this draft? (your words = settings)
    ownersword.hooks.owner_typed_confirm    Claude Code hook: what the owner really typed, and which drafts were shown before it
    ownersword.hooks.compact_carry          helper: keeps the human's words across context compaction
    ownersword.hooks.db_schema_hint         helper: real table and column names after a wrong guess
"""

__version__ = "0.7.2rc1"
