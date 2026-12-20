# SPDX-License-Identifier: MIT
"""OwnersWord: guardrails that keep AI agents from acting without the owner's own word.

Modules:
    ownersword.send_gate   two-call draft / confirm gate with an audit table (SQLite)
    ownersword.bridge      record-then-replay bridge for an event-driven agent
    ownersword.hooks.*     Claude Code guard hooks, run as `python3 -m ownersword.hooks.<name>`
"""

__version__ = "0.1.0"
