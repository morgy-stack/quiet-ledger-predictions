"""Quiet Ledger: the trading rules, as pure functions with no network or clock of their own.

The one trade: buy NO on "will X happen by <date>" contracts that end inside the race and
already ask 99c or more, hold them to settlement, and keep every name small.
README.md has the measurements behind each number here.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import math
import re

# ---- what may be bought -------------------------------------------------------------
MIN_ASK = 0.99          # below this, past deadline NOs paid nothing or lost after costs
MAX_ASK = 0.999         # at 1.000 there is nothing left to earn
MAX_SPREAD = 0.0021     # two ticks: the venue marks a holding at the bid
MIN_HOURS_LEFT = 2.0    # no new buying in a contract's last two hours
DEADLINE_WORDS = ("-by-", "-before-", "-in-")
# Markets on a price path are not news deadlines: near-certain ones lost most often in the test.
PRICE_WORDS = ("bitcoin", "ethereum", "solana", "xrp", "btc-", "eth-", "price", "above", "below", "dip-to", "reach")

# ---- how much ------------------------------------------------------------------------
NAME_CAP = 0.10         # of equity, in one contract
GROUP_CAP = 0.25        # of equity, in contracts one piece of news could hit together
TOTAL_CAP = 0.97        # of equity, in all contracts
SLICE = 0.0025          # of equity, in one order: small, so a week has well over 80 orders under one tag
BOOK_SHARE = 0.08       # of the whole visible ask side a minute (the venue's own limit is 10%)
MIN_ORDER_USD = 50.0
FEE_RATE = 0.05         # taker fee = FEE_RATE * price * (1 - price) per contract
GROUPS = {
    "iran": ("iran", "hormuz", "houthi"),
    "cuba": ("cuba", "canel"),
    "russia": ("russia", "ukraine", "putin"),
    "congress": ("clarity-act", "become-law", "signed-into-law"),
}

# ---- when to leave early -------------------------------------------------------------
STOP_BID = 0.97         # a bid under this ...
STOP_READS = 3          # ... on this many readings in a row means real news: sell


@dataclass(frozen=True)
class Contract:
    symbol: str
    token: str
    slug: str
    ends_at: float


@dataclass(frozen=True)
class Book:
    bid: float
    ask: float
    ask_size: float       # contracts offered at the best ask
    ask_total: float      # contracts offered on the whole ask side


@dataclass(frozen=True)
class Buy:
    contract: Contract
    qty: float
    price: float


def venue_symbol(slug: str, side: str, token: str) -> str:
    """predicted.gg's name for one side of a Polymarket market (64 characters at most)."""
    suffix = f"_{side}.POLYMARKET"
    base = re.sub(r"[^A-Z0-9]+", "_", slug.upper()).strip("_")
    room = 64 - len(suffix)
    if len(base) > room:
        tail = hashlib.sha256(f"{base}:{token}".encode()).hexdigest()[:8].upper()
        base = base[: room - 9].rstrip("_") + "_" + tail
    return base + suffix


def is_deadline_market(slug: str) -> bool:
    return any(w in slug for w in DEADLINE_WORDS) and not any(w in slug for w in PRICE_WORDS)


def group_of(slug: str) -> str:
    for name, words in GROUPS.items():
        if any(w in slug for w in words):
            return name
    return slug


def net_yield(ask: float) -> float:
    """What a dollar spent at this ask earns if the contract pays $1, after the fee."""
    cost = ask + FEE_RATE * ask * (1.0 - ask)
    return (1.0 - cost) / cost


def buyable(contract: Contract, book: Book, now: float, last_end: float) -> bool:
    return (
        is_deadline_market(contract.slug)
        and now + MIN_HOURS_LEFT * 3600 < contract.ends_at <= last_end
        and MIN_ASK - 1e-9 <= book.ask <= MAX_ASK + 1e-9
        and 0.0 < book.ask - book.bid <= MAX_SPREAD
        and net_yield(book.ask) > 0.0
    )


def plan_buys(
    contracts: dict[str, Contract],
    books: dict[str, Book],
    held_usd: dict[str, float],
    slugs: dict[str, str],
    equity: float,
    cash: float,
    now: float,
    last_end: float,
    barred: set[str],
) -> list[Buy]:
    """At most one slice per contract, best net yield first, inside every cap.

    held_usd is the dollars already in each symbol, open orders included; slugs names them for the groups.
    """
    total = sum(held_usd.values())
    groups: dict[str, float] = {}
    for symbol, usd in held_usd.items():
        g = group_of(slugs.get(symbol, symbol))
        groups[g] = groups.get(g, 0.0) + usd
    ready = [
        c for s, c in contracts.items()
        if s in books and s not in barred and buyable(c, books[s], now, last_end)
    ]
    ready.sort(key=lambda c: (-net_yield(books[c.symbol].ask), c.symbol))
    plan: list[Buy] = []
    for c in ready:
        book, g = books[c.symbol], group_of(c.slug)
        unit = book.ask + FEE_RATE * book.ask * (1.0 - book.ask)
        room = min(
            SLICE * equity,
            NAME_CAP * equity - held_usd.get(c.symbol, 0.0),
            GROUP_CAP * equity - groups.get(g, 0.0),
            TOTAL_CAP * equity - total,
            cash - (1.0 - TOTAL_CAP) * equity,
        )
        qty = math.floor(min(room / unit, book.ask_size, BOOK_SHARE * book.ask_total))
        usd = qty * unit
        if usd < MIN_ORDER_USD:
            continue
        plan.append(Buy(c, float(qty), book.ask))
        groups[g] = groups.get(g, 0.0) + usd
        total += usd
        cash -= usd
    return plan


def stop_reads(previous: int, bid: float) -> int:
    """How many readings in a row the bid has been under the stop."""
    return previous + 1 if bid < STOP_BID else 0
