from datetime import UTC, datetime
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from gex.config import Settings
from gex.presentation import board_data
from gex.providers import DemoProvider, YahooProvider
from gex.worker import RefreshPlan, Result


class CoverageTests(TestCase):
    def test_expiry_rollover_even_within_the_same_session(self):
        analysis = Settings("config.example.json").values["analysis"]
        demo = DemoProvider()
        for day in (8, 9, 10, 11):
            before = datetime(2026, 12, day, 20, 59, tzinfo=UTC)
            previous = board_data(demo.snapshot("SPY", before, "all"), analysis, True)
            for symbol, hour, expected in (("SPY", 20, True), ("SPY", 21, False), ("QQQ", 20, False)):
                with self.subTest(day=day, symbol=symbol, hour=hour):
                    near = demo.snapshot(symbol, before.replace(hour=hour))
                    card = board_data(near, analysis, previous=previous)
                    self.assertEqual(card["all"] is not None, expected)

    def test_switching_never_drops_pending_watchlist_work(self):
        # A real provider is serial. Force a selection between every pair of
        # responses so the ordering is reproducible without timing a thread.
        for size in (7, 20, 100):
            with self.subTest(size=size):
                plan = RefreshPlan()
                symbols = [f"S{i}" for i in range(size)]
                plan.schedule(symbols, symbols[0], symbols, False)
                completed = []
                for i, symbol in enumerate([symbols[0], *reversed(symbols[1:])]):
                    job = plan.take("demo", {}, symbol)
                    assert job is not None
                    self.assertEqual(job.symbol, symbol)
                    self.assertEqual(job.coverage, "near")
                    if i + 1 < size:
                        next_symbol = symbols[-1 - i]
                        plan.schedule(symbols, next_symbol, (next_symbol,), False)
                    self.assertTrue(plan.finish(Result(job)))
                    completed.append(symbol)
                self.assertCountEqual(completed, symbols)
                self.assertIsNone(plan.take("demo", {}, symbols[0]))

    def test_old_results_do_not_revive_removed_symbols_or_providers(self):
        for reset in (False, True):
            plan = RefreshPlan()
            plan.schedule(["SPY", "QQQ"], "SPY", ["SPY", "QQQ"], True)
            old = plan.take("demo", {}, "SPY")
            assert old is not None
            if reset:
                plan.reset()
            plan.schedule(["QQQ"], "QQQ", ["QQQ"], False)
            self.assertFalse(plan.finish(Result(old)))
            current = plan.take("yahoo", {}, "QQQ")
            assert current is not None
            self.assertEqual((current.symbol, current.coverage), ("QQQ", "near"))
            self.assertFalse(plan.finish(Result(old)))
            self.assertTrue(plan.finish(Result(current)))
            self.assertIsNone(plan.take("yahoo", {}, "QQQ"))

    def test_raw_chain_cache_expires_and_respects_active_symbols(self):
        settings = Settings("config.example.json").values
        ticker = Mock(options=["2026-12-09", "2026-12-10"])
        provider = YahooProvider(settings["yahoo"], settings["analysis"], lambda symbol: ticker)
        now = datetime(2026, 12, 9, 20, 59, tzinfo=UTC)
        with patch("gex.providers.yahoo.monotonic", return_value=100) as clock, patch("gex.providers.yahoo.sleep"):
            for symbol in ("SPY", "^SPX", "NVDA"):
                provider._first_chain(symbol, now)
            provider.retain(["SPX", "SPY"], Event())
            self.assertEqual({key[0] for key in provider.cache}, {"SPY", "^SPX"})
            provider._first_chain("SPY", now)
            self.assertEqual(ticker.option_chain.call_count, 3)
            provider._first_chain("SPY", now.replace(hour=21))
            self.assertEqual(ticker.option_chain.call_count, 4)
            clock.return_value += settings["yahoo"]["cache_seconds"]
            provider.retain(["SPX", "SPY"], Event())
            self.assertFalse(provider.cache)
