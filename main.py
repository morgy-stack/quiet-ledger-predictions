"""Sandbox entrypoint: hands the grader this repository's signed bind receipt.

The trading bot itself is bot/quiet_ledger.py and runs on the entrant's own machine.
"""

import json
import os
from pathlib import Path
import sys

source = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot")) / "PREDICTED.json"
target = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")) / "PREDICTED.json"

try:
    raw = source.read_bytes()
    missing = {"handle", "order", "receipt"} - json.loads(raw).keys()
except (OSError, ValueError) as error:
    sys.exit(f"cannot read the bind receipt {source}: {error}")
if missing:
    sys.exit(f"the bind receipt lacks {', '.join(sorted(missing))}")
target.parent.mkdir(parents=True, exist_ok=True)
target.write_bytes(raw)
