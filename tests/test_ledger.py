"""Offline tests: python3.13 -m unittest discover -s tests"""

from pathlib import Path
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bot"))
import quiet_ledger as ql  # noqa: E402
import rules  # noqa: E402

NOW = 1_000_000.0
END = NOW + 4 * 86400


def contract(slug: str, end: float = END) -> rules.Contract:
    return rules.Contract(rules.venue_symbol(slug, "NO", "t-" + slug), "t-" + slug, slug, end)


def book(ask: float = 0.992, size: float = 1e6, total: float = 1e7, spread: float = 0.001) -> rules.Book:
    return rules.Book(ask - spread, ask, size, total)


def plan(cs, bks, held=None, equity=100_000.0, cash=100_000.0, barred=()):
    by = {c.symbol: c for c in cs}
    books = {c.symbol: b for c, b in zip(cs, bks)}
    slugs = {c.symbol: c.slug for c in cs}
    return rules.plan_buys(by, books, held or {}, slugs, equity, cash, NOW, END, set(barred))


class Rules(unittest.TestCase):
    def test_symbol_matches_the_venue(self):
        self.assertEqual(rules.venue_symbol("putin-out-before-2027-346", "NO", "x"), "PUTIN_OUT_BEFORE_2027_346_NO.POLYMARKET")
        self.assertLessEqual(len(rules.venue_symbol("a-very-long-slug-" * 8, "NO", "x")), 64)

    def test_only_near_certain_deadline_markets(self):
        ok = contract("x-out-before-2027")
        self.assertTrue(rules.buyable(ok, book(), NOW, END))
        self.assertFalse(rules.buyable(ok, book(0.985), NOW, END))
        self.assertFalse(rules.buyable(ok, book(1.0), NOW, END))
        self.assertFalse(rules.buyable(ok, book(spread=0.004), NOW, END))
        self.assertFalse(rules.buyable(contract("will-bitcoin-dip-to-35000-by-december-31"), book(), NOW, END))
        self.assertFalse(rules.buyable(contract("ceasefire-continues-through-december-31"), book(), NOW, END))
        self.assertFalse(rules.buyable(contract("x-by-june-30", END + 1), book(), NOW, END))
        self.assertFalse(rules.buyable(contract("x-by-today", NOW + 3600), book(), NOW, END))

    def test_yield_is_after_the_fee(self):
        self.assertAlmostEqual(rules.net_yield(0.99), (1 - 0.990495) / 0.990495)
        self.assertGreater(rules.net_yield(0.999), 0)

    def test_caps_hold_when_filled_to_the_end(self):
        slugs = [f"{w}-event-{i}-by-december-31" for i in range(6) for w in ("iran", "cuba", "other", "misc")]
        cs = [contract(s) for s in slugs]
        held, cash = {}, 100_000.0
        for _ in range(200):
            buys = plan(cs, [book()] * len(cs), held, cash=cash)
            if not buys:
                break
            for b in buys:
                usd = b.qty * (b.price + rules.FEE_RATE * b.price * (1 - b.price))
                self.assertLessEqual(usd, rules.SLICE * 100_000 + 1)
                held[b.contract.symbol] = held.get(b.contract.symbol, 0) + usd
                cash -= usd
        self.assertLessEqual(sum(held.values()), 97_000.01)
        self.assertGreater(sum(held.values()), 90_000)
        self.assertLessEqual(max(held.values()), 10_000.01)
        iran = sum(v for s, v in held.items() if s.startswith("IRAN"))
        self.assertLessEqual(iran, 25_000.01)

    def test_book_limits_and_bars(self):
        c = contract("x-by-december-31")
        self.assertEqual(plan([c], [book(size=200)])[0].qty, 200)
        self.assertEqual(plan([c], [book(total=2_000)])[0].qty, 160)
        self.assertEqual(plan([c], [book(size=20)]), [])
        self.assertEqual(plan([c], [book()], barred=[c.symbol]), [])

    def test_stop_needs_readings_in_a_row(self):
        n = 0
        for bid in (0.96, 0.96, 0.98, 0.96, 0.95, 0.9):
            n = rules.stop_reads(n, bid)
        self.assertEqual(n, 3)


class FakeFeed:
    def __init__(self, cs, bk):
        self.cs, self.bk = {c.symbol: c for c in cs}, bk

    def contracts(self, listed):
        return dict(self.cs)

    def books(self, contracts):
        return {c.symbol: self.bk for c in contracts}


class FakeVenue(ql.DryVenue):
    def __init__(self):
        super().__init__("k")
        self.sent, self.fail = [], None

    def listed(self):
        return set()

    def send(self, order):
        self.sent.append(order)
        if self.fail:
            raise self.fail
        return super().send(order)


class Loop(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.state = Path(self.dir.name) / "s.json"
        self.c = contract("x-by-december-31", min(time.time() + 86400, ql.LAST_END))
        self.feed, self.venue = FakeFeed([self.c], book()), FakeVenue()
        self.bot = self.make()

    def make(self):
        b = ql.Ledger(self.venue, self.feed, "abcdef12", self.state, None)
        b.log = lambda text: None
        return b

    def test_buys_to_the_cap_then_holds_with_rising_tags(self):
        for _ in range(50):
            self.bot.cycle()
        ids = [o["client_order_id"] for o in self.venue.sent]
        self.assertEqual(ids, [f"mf1.abcdef12.{i + 1}" for i in range(len(ids))])
        self.assertIn(len(ids), (40, 41))
        self.assertLessEqual(self.venue.held[self.c.symbol][1], 10_000)
        self.assertGreater(self.venue.held[self.c.symbol][1], 9_900)
        self.assertTrue(all(o["asset_class"] == "prediction" and isinstance(o["qty"], str) for o in self.venue.sent))

    def test_lost_answer_repeats_the_same_order_after_a_restart(self):
        self.venue.fail = RuntimeError("timeout")
        with self.assertRaises(RuntimeError):
            self.bot.cycle()
        self.venue.fail = None
        again = self.make()
        again.cycle()   # re-sends the unconfirmed order and buys nothing else in that contract yet
        self.assertEqual(len(self.venue.sent), 2)
        self.assertEqual(self.venue.sent[0], self.venue.sent[1])
        again.cycle()
        self.assertEqual(self.venue.sent[2]["client_order_id"], "mf1.abcdef12.2")

    def test_refused_order_is_dropped_and_its_number_not_reused(self):
        self.venue.fail = ql.Refused("422 volume_cap")
        self.bot.cycle()
        self.assertEqual(self.bot.state["open"], {})
        self.venue.fail = None
        self.bot.cycle()
        self.assertEqual(self.venue.sent[-1]["client_order_id"], "mf1.abcdef12.2")

    def test_stop_sells_everything_and_never_buys_back(self):
        self.bot.cycle()
        self.feed.bk = book(0.95)
        for _ in range(4):
            self.bot.cycle()
        self.assertEqual([o["side"] for o in self.venue.sent], ["buy", "sell"])
        self.assertEqual(self.venue.held, {})
        self.feed.bk = book()
        self.bot.cycle()
        self.assertEqual(len(self.venue.sent), 2)

    def test_loop_survives_errors(self):
        self.venue.account = lambda: 1 / 0
        self.bot.run(cycles=1)


if __name__ == "__main__":
    unittest.main()
