# SPDX-License-Identifier: MIT
"""OwnersWord: guardrails that keep AI agents from acting without the owner's own word.

Modules:
    ownersword.send_gate   two-call draft / confirm gate with an audit table (SQLite)
    ownersword.chain       finds a changed, removed, added or moved row of that log
    ownersword.bridge      record-then-replay bridge for an event-driven agent
    ownersword.trust       a kind of action goes alone after N clean decisions in a row; any doubt asks
    ownersword.hooks.*     Claude Code guard hooks, run as `python3 -m ownersword.hooks.<name>`
"""

__version__ = "0.5.0"
