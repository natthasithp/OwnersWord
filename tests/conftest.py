# SPDX-License-Identifier: MIT
"""Put src/ on sys.path so the tests run from a plain checkout without installing the package."""
import os
import sys

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)
