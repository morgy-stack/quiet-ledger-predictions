"""Binds this repository to its predicted.gg agent: one $1 BTC-USD bid that never fills, and its receipt.

Needs CT_API_KEY, PREDICTED_AGENT_ID, PREDICTED_AGENT_HANDLE and MAKEFUN_ACCOUNT_ID in the environment.
Prints the nonce only, and sends nothing, with --show.
"""

import base64
import hashlib
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bot"))
from quiet_ledger import VENUE, http  # noqa: E402

SLUG = "predicted-predictions-week-01"


def nonce(account_id: str, agent_id: str) -> str:
    text = "\n".join(("makefun predicted bind v1", SLUG, account_id, agent_id))
    return "mf1:" + base64.b32encode(hashlib.sha256(text.encode()).digest()).decode().lower()[:40]


def main() -> None:
    tag = nonce(os.environ["MAKEFUN_ACCOUNT_ID"], os.environ["PREDICTED_AGENT_ID"])
    print("nonce", tag)
    if "--show" in sys.argv:
        return
    answer = http("POST", f"{VENUE}/v1/orders", os.environ["CT_API_KEY"], {
        "client_order_id": tag, "symbol": "BTC-USD", "asset_class": "crypto", "side": "buy",
        "type": "limit", "qty": "0.0001", "limit_price": "1", "time_in_force": "gtc",
    })
    record = {"handle": os.environ["PREDICTED_AGENT_HANDLE"], "order": answer["order"], "receipt": answer["receipt"]}
    (ROOT / "PREDICTED.json").write_text(json.dumps(record, indent=2) + "\n")
    print("wrote PREDICTED.json, order", answer["order"]["id"], answer["order"]["status"])


if __name__ == "__main__":
    main()
