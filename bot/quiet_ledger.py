"""Quiet Ledger: the live loop (Python 3.13, standard library only). Rules are in rules.py.

Environment:
  CT_API_KEY    key of the bound predicted.gg agent (kept in .env, never committed)
  RACE_COMMIT8  first 8 hex characters of the submitted commit; tags every order
  DRY_RUN=1     read live prices, simulate fills from $100,000, send no order
  CYCLES=n      stop after n cycles (for checks)

Prices come from Polymarket's public API, since predicted.gg serves none.
"""

from __future__ import annotations

from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rules  # noqa: E402

VENUE = "https://api.predicted.gg"
GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
OPENS = datetime(2026, 12, 26, 23, 47, tzinfo=timezone.utc).timestamp()
DEADLINE = datetime(2027, 1, 2, 23, 47, tzinfo=timezone.utc).timestamp()
# Contracts ending 31 December, New York time, end at 05:00Z on 1 January, with time left to settle.
LAST_END = datetime(2027, 1, 1, 6, 0, tzinfo=timezone.utc).timestamp()
CYCLE_SEC = 75          # longer than the venue's one-minute volume window
LIST_SEC = 1800         # how often the contract list is read again
ORDER_TTL = 60          # an unfilled buy is cancelled after this long
FINAL = {"filled", "cancelled", "rejected", "expired"}
ROOT = Path(__file__).resolve().parent.parent


class Refused(Exception):
    """The venue answered, and will not take the order as sent."""


def http(method: str, url: str, key: str = "", body: object = None, tries: int = 5) -> dict | list:
    headers = {"User-Agent": "quiet-ledger", "Accept": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    for attempt in range(tries):
        wait = 2.0 ** attempt
        try:
            with urlopen(Request(url, data=data, headers=headers, method=method), timeout=20) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except HTTPError as e:
            text = e.read().decode("utf-8", "replace")[:500]
            if e.code != 429 and e.code < 500:
                raise Refused(f"{e.code} {text}") from e
            error: Exception = RuntimeError(f"HTTP {e.code} {text[:160]}")
            wait = max(wait, float(e.headers.get("Retry-After") or 0))
        except (URLError, TimeoutError, OSError, ValueError) as e:
            error = e
        if attempt + 1 < tries:
            time.sleep(min(wait, 30.0))
    raise RuntimeError(f"{method} {url.split('?')[0]} failed {tries} times: {error}")


class Feed:
    """Polymarket: which contracts exist, and their order books."""

    def contracts(self, listed: set[str]) -> dict[str, rules.Contract]:
        found: dict[str, rules.Contract] = {}
        for offset in range(0, 2000, 100):
            page = http("GET", f"{GAMMA}/markets?active=true&closed=false&order=volume24hr&ascending=false&limit=100&offset={offset}")
            for m in page:
                tokens = m.get("positionIds" if m.get("version") == "v2" else "clobTokenIds") or []
                tokens = json.loads(tokens) if isinstance(tokens, str) else tokens
                if len(tokens) != 2 or not m.get("slug") or not m.get("endDate"):
                    continue
                symbol = rules.venue_symbol(m["slug"], "NO", tokens[1])
                if symbol in listed:
                    ends = datetime.fromisoformat(m["endDate"].replace("Z", "+00:00")).timestamp()
                    found[symbol] = rules.Contract(symbol, tokens[1], m["slug"], ends)
            if len(page) < 100 or len(found) == len(listed):
                break
        return found

    def books(self, contracts: list[rules.Contract]) -> dict[str, rules.Book]:
        if not contracts:
            return {}
        by_token = {c.token: c.symbol for c in contracts}
        out: dict[str, rules.Book] = {}
        for b in http("POST", f"{CLOB}/books", body=[{"token_id": t} for t in by_token]):
            bids = [(float(x["price"]), float(x["size"])) for x in b.get("bids") or []]
            asks = [(float(x["price"]), float(x["size"])) for x in b.get("asks") or []]
            if not bids or not asks or b.get("asset_id") not in by_token:
                continue
            ask = min(p for p, _ in asks)
            out[by_token[b["asset_id"]]] = rules.Book(
                max(p for p, _ in bids), ask, sum(s for p, s in asks if p == ask), sum(s for _, s in asks)
            )
        return out


class Venue:
    """predicted.gg, with this agent's key."""

    def __init__(self, key: str) -> None:
        self.key = key

    def get(self, path: str) -> dict:
        return http("GET", VENUE + path, self.key)

    def pages(self, path: str) -> list[dict]:
        items: list[dict] = []
        cursor = ""
        while True:
            page = self.get(path + (f"&cursor={quote(cursor, safe='')}" if cursor else ""))
            items += page["items"]
            cursor = page.get("next_cursor") or "" if page.get("has_more") else ""
            if not cursor:
                return items

    def listed(self) -> set[str]:
        items = self.pages("/v1/instruments?asset_class=prediction&resolution_status=open&limit=500")
        return {
            i["symbol"] for i in items
            if i["tradable"] and not i.get("close_only") and i["symbol"].endswith("_NO.POLYMARKET")
        }

    def account(self) -> tuple[float, float]:
        a = self.get("/v1/account")
        return float(a["equity"]), float(a["cash"])

    def positions(self) -> dict[str, dict]:
        return {p["symbol"]: p for p in self.get("/v1/positions").get("items", []) if float(p["qty"]) > 0}

    def send(self, order: dict) -> dict:
        return http("POST", f"{VENUE}/v1/orders", self.key, order)["order"]

    def order(self, order_id: str) -> dict:
        return self.get(f"/v1/orders/{order_id}")

    def cancel(self, order_id: str) -> None:
        http("DELETE", f"{VENUE}/v1/orders/{order_id}", self.key)


class DryVenue(Venue):
    """The real contract list, with an account and fills kept in memory."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.cash = 100_000.0
        self.held: dict[str, list[float]] = {}   # symbol -> [qty, cost]
        self.done: dict[str, dict] = {}

    def account(self) -> tuple[float, float]:
        return self.cash + sum(cost for _, cost in self.held.values()), self.cash

    def positions(self) -> dict[str, dict]:
        return {s: {"symbol": s, "qty": str(q), "cost_basis": str(c)} for s, (q, c) in self.held.items() if q > 0}

    def send(self, order: dict) -> dict:
        qty = float(order["qty"])
        price = float(order.get("limit_price") or rules.STOP_BID)
        fee = rules.FEE_RATE * price * (1 - price) * qty
        if order["side"] == "buy":
            self.cash -= qty * price + fee
            lot = self.held.setdefault(order["symbol"], [0.0, 0.0])
            lot[0] += qty
            lot[1] += qty * price
        else:
            self.cash += qty * price - fee
            self.held.pop(order["symbol"], None)
        done = {"id": "dry-" + order["client_order_id"], "status": "filled", "filled_qty": order["qty"], "avg_fill_price": str(price)}
        self.done[done["id"]] = done
        return done

    def order(self, order_id: str) -> dict:
        return self.done[order_id]

    def cancel(self, order_id: str) -> None:
        return None


class Ledger:
    def __init__(self, venue: Venue, feed: Feed, commit8: str, state_path: Path, log_path: Path | None) -> None:
        self.venue, self.feed, self.commit8 = venue, feed, commit8
        self.state_path, self.log_path = state_path, log_path
        self.state = {"n": 0, "open": {}, "low": {}, "stopped": [], "slugs": {}, "tokens": {}, "fills": 0}
        if state_path.exists():
            self.state.update(json.loads(state_path.read_text()))
        self.contracts: dict[str, rules.Contract] = {}
        self.next_list = 0.0

    def log(self, text: str) -> None:
        line = f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ} {text}"
        print(line, flush=True)
        if self.log_path:
            with self.log_path.open("a") as f:
                f.write(line + "\n")

    def save(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1))
        os.replace(tmp, self.state_path)

    # ---- orders ----------------------------------------------------------------------
    def submit(self, symbol: str, side: str, qty: str, price: float | None) -> None:
        """Records the order before sending it, so a crash or a lost answer never loses or repeats one."""
        self.state["n"] += 1
        order = {
            "client_order_id": f"mf1.{self.commit8}.{self.state['n']}",
            "symbol": symbol,
            "asset_class": "prediction",
            "side": side,
            "type": "limit" if price is not None else "market",
            "qty": qty,
            "time_in_force": "gtc",
        }
        if price is not None:
            order["limit_price"] = f"{price:.3f}"
        self.state["open"][order["client_order_id"]] = {"order": order, "id": None, "at": time.time()}
        self.save()
        self.push(order["client_order_id"])

    def push(self, cid: str) -> None:
        """Sends a recorded order. The venue answers a repeat with the first order, so this is safe to retry."""
        rec = self.state["open"][cid]
        o = rec["order"]
        try:
            rec["id"] = self.venue.send(o)["id"]
            self.log(f"SENT {cid} {o['side']} {o['qty']} {o['symbol']} @ {o.get('limit_price', 'market')}")
        except Refused as e:
            self.log(f"REFUSED {cid} {o['side']} {o['qty']} {o['symbol']}: {e}")
            del self.state["open"][cid]
        self.save()

    def follow(self) -> None:
        """Takes every open order to its final status; cancels a buy that has rested too long."""
        for cid in list(self.state["open"]):
            rec = self.state["open"][cid]
            if rec["id"] is None:
                if rec["order"]["side"] == "buy" and time.time() - rec["at"] > 600:
                    self.log(f"re-sending {cid} from an earlier run to learn its fate")
                self.push(cid)
                continue
            o = self.venue.order(rec["id"])
            if o["status"] in FINAL:
                if float(o.get("filled_qty") or 0) > 0:
                    self.state["fills"] += 1
                self.log(f"DONE {cid} {o['status']} filled={o.get('filled_qty')} avg={o.get('avg_fill_price')} {o.get('reason') or ''}")
                del self.state["open"][cid]
            elif time.time() - rec["at"] > ORDER_TTL and not o.get("cancel_requested"):
                try:
                    self.venue.cancel(rec["id"])
                except Refused as e:
                    self.log(f"cancel {cid}: {e}")
        self.save()

    # ---- one cycle -------------------------------------------------------------------
    def refresh_list(self) -> None:
        if time.time() < self.next_list:
            return
        self.contracts = self.feed.contracts(self.venue.listed())
        self.next_list = time.time() + LIST_SEC
        fits = [c for c in self.contracts.values() if rules.is_deadline_market(c.slug) and c.ends_at <= LAST_END]
        for c in fits:
            self.state["slugs"][c.symbol] = c.slug
            self.state["tokens"][c.symbol] = c.token
        self.log(f"list: {len(self.contracts)} NO contracts matched, {len(fits)} are deadline markets ending in the race")

    def cycle(self) -> None:
        self.follow()
        try:
            self.refresh_list()
        except (RuntimeError, Refused) as e:   # go on with the last list; holdings still need watching
            self.log(f"list not refreshed: {e}")
        now = time.time()
        equity, cash = self.venue.account()
        positions = self.venue.positions()

        watch = dict(self.contracts)
        for s in positions:
            if s not in watch and s in self.state["tokens"]:
                watch[s] = rules.Contract(s, self.state["tokens"][s], self.state["slugs"][s], 0.0)
        wanted = [c for s, c in watch.items() if s in positions or (rules.is_deadline_market(c.slug) and c.ends_at <= LAST_END)]
        books = self.feed.books(wanted)

        busy = {r["order"]["symbol"] for r in self.state["open"].values()}
        for s, p in positions.items():
            if s not in books:
                continue
            low = rules.stop_reads(self.state["low"].get(s, 0), books[s].bid)
            self.state["low"][s] = low
            selling = any(r["order"]["symbol"] == s and r["order"]["side"] == "sell" for r in self.state["open"].values())
            if low >= rules.STOP_READS and not selling:
                self.log(f"STOP {s}: bid {books[s].bid} for {low} readings")
                if s not in self.state["stopped"]:
                    self.state["stopped"].append(s)
                self.submit(s, "sell", p["qty"], None)
        self.save()

        held = {s: float(p.get("cost_basis") or 0) for s, p in positions.items()}
        for r in self.state["open"].values():
            o = r["order"]
            if o["side"] == "buy" and "limit_price" in o:
                usd = float(o["qty"]) * float(o["limit_price"])
                held[o["symbol"]] = held.get(o["symbol"], 0.0) + usd
                cash -= usd
        barred = set(self.state["stopped"]) | busy
        plan = rules.plan_buys(watch, books, held, self.state["slugs"], equity, cash, now, LAST_END, barred)
        for b in plan:
            self.submit(b.contract.symbol, "buy", f"{b.qty:.0f}", b.price)
        used = sum(held.values())
        self.log(
            f"BEAT equity={equity:.2f} cash={cash:.2f} held={100 * used / equity:.1f}% names={len(positions)} "
            f"orders_filled={self.state['fills']} new={len(plan)} open={len(self.state['open'])}"
        )

    def run(self, cycles: int = 0) -> None:
        done = 0
        while time.time() < DEADLINE:
            started = time.time()
            try:
                self.cycle()
            except Exception as e:   # a week-long bot must outlive any one bad answer
                self.log(f"ERROR {type(e).__name__}: {str(e)[:300]}")
            done += 1
            if cycles and done >= cycles:
                return
            time.sleep(max(1.0, min(CYCLE_SEC - (time.time() - started), DEADLINE - time.time())))
        self.log("deadline reached, stopping")


def main() -> int:
    dry = os.environ.get("DRY_RUN") == "1"
    key = os.environ.get("CT_API_KEY", "").strip()
    commit8 = "0" * 8 if dry else os.environ.get("RACE_COMMIT8", "").strip().lower()
    if not key or not re.fullmatch(r"[0-9a-f]{8}", commit8):
        print("CT_API_KEY and RACE_COMMIT8 (8 hex characters) are required", file=sys.stderr)
        return 2
    if time.time() < OPENS:
        print("the race has not opened", file=sys.stderr)
        return 2
    logs = Path(os.environ.get("LOG_DIR") or ROOT / "logs")
    logs.mkdir(parents=True, exist_ok=True)
    name = "dry" if dry else "live"
    lock = (logs / f"{name}.lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("another copy of the bot is running", file=sys.stderr)
        return 3
    state = logs / f"{name}.state.json"
    if dry:
        state.unlink(missing_ok=True)
    bot = Ledger(DryVenue(key) if dry else Venue(key), Feed(), commit8, state, logs / f"{name}.log")
    bot.log(f"start dry={dry} commit8={commit8} next_order={bot.state['n'] + 1}")
    bot.run(int(os.environ.get("CYCLES", "0")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
