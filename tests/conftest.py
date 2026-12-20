# SPDX-License-Identifier: MIT
"""Put the package modules on sys.path so tests import them by name."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for sub in ("hooks", "send_gate", "record_replay"):
    path = os.path.join(ROOT, sub)
    if path not in sys.path:
        sys.path.insert(0, path)
