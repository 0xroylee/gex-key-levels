from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import pandas as pd

from gex.calibration import COEFFICIENTS, TEST, TRAIN, evaluate, validate
from gex.collector import Collector, Tracking
from gex.config import Settings
from gex.history import MODES, History, Observation, Record, Score, horizon
from gex.model import NY
from gex.probability import laws, predict, profile
from gex.providers import YahooProvider


class ForecastTests(TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 11, 12, tzinfo=NY)
        self.target = horizon(self.now)
        self.at = int(self.now.timestamp())
        self.day = self.target.day.isoformat()
        self.obs = Observation("SPY", self.at, self.at, self.target.opening, self.target.closing,
                               100., .2, self.day, .04, {self.day: [(98., -1.), (101., 3.)]},
                               {self.day: .2}, 99., 100.)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def test_friday_single_chain_pacing_and_replay(self):
        cfg = Settings("config.example.json").values
        ticker = Mock(options=[self.day])
        chain = Mock(underlying={"regularMarketPrice":100, "regularMarketTime":self.at})
        chain.calls = chain.puts = pd.DataFrame([dict(strike=100, impliedVolatility=.2, openInterest=12)])
        ticker.option_chain.return_value = chain
        source = YahooProvider(cfg["yahoo"], cfg["analysis"], lambda _: ticker)
        service = Collector()
        self.addCleanup(service.close)
        ctx = Tracking("SPY", ("SPY", "QQQ"), self.folder, True)
        service.set_context(ctx)
        with patch("gex.collector.datetime") as clock, patch.object(source, "minutes", return_value=[]) as prices, \
                patch("gex.providers.yahoo.sleep"):
            clock.now.return_value = self.now
            for _ in range(10):
                service.idle(source, self.now)
                if not service.output.empty():
                    service.output.get_nowait()
            self.assertEqual(prices.call_count, 2)
            self.assertEqual(ticker.option_chain.call_count, 2)
            store = service.history
            assert store is not None
            records = list(store.records("SPY", self.day))
            self.assertEqual(len(records), 1)
            self.assertEqual(len(records[0].obs.levels), 1)
            self.assertEqual(records[0].obs.expiry, self.day)
            self.assertIn("range", records[0].predictions)
            service.idle(source, self.now+timedelta(minutes=1))
            self.assertEqual(prices.call_args.args, ("SPY", "1d"))
            service.output.get_nowait()
            self.assertEqual(ticker.option_chain.call_count, 2)
            service.set_context(replace(ctx, auto=False, replay=self.day))
            service.idle(source, self.now+timedelta(minutes=20))
            replay = service.output.get_nowait()
            self.assertEqual(replay.records[0].obs.at, self.at)
            self.assertEqual(replay.results, [])
            self.assertEqual(ticker.option_chain.call_count, 2)

    def test_gating_by_held_out_day_and_downgrade(self):
        # Synthetic loss fixture, not evidence of predictive value.
        def sample(best):
            return {k: [(0. if k == best else .5, 0), (1. if k == best else .5, 1)] for k in COEFFICIENTS}

        days = [sample(.15)] * (TRAIN + TEST)
        self.assertIsNone(evaluate(days[:-1]).coefficient)
        self.assertEqual(evaluate(days).coefficient, .15)
        self.assertIsNone(evaluate(days + [sample(0.)]*50).coefficient)
        self.assertIsNone(evaluate([sample(0.)]*80).coefficient)
        score = evaluate(days)
        record = predict(self.obs, {"close":score})
        self.assertIsNotNone(laws(record, "close")[1])
        for mode in ("touch", "range"):
            self.assertIsNone(laws(record, mode)[1])
        preview = replace(record, obs=replace(self.obs, at=self.target.opening-60))
        self.assertIsNone(laws(preview, "close")[1])

    def test_no_future_days_or_cross_ticker_training(self):
        store = History(self.folder)
        self.addCleanup(store.close)
        with store.db:
            for ticker in ("SPY", "QQQ"):
                for i in range(50):
                    store.save(predict(replace(self.obs, symbol=ticker, at=self.at+i*60), {}))
                store.prices(ticker, [(self.target.closing-60,100.,102.,99.,101.)], self.target.closing)
        self.assertEqual(validate(store, "SPY", self.day)["close"].days, 0)
        scores = validate(store, "SPY", "2026-12-12")
        self.assertEqual(scores["close"].days, 1)
        self.assertEqual(scores["touch"].days, 0)
        self.assertEqual(scores["range"].days, 0)
        self.assertEqual(validate(store, "NVDA", "2026-12-12")["close"].days, 0)

    def test_saved_predictions_are_immutable(self):
        store = History(self.folder)
        self.addCleanup(store.close)
        r = predict(self.obs, {mode:Score(coefficient=.15) for mode in MODES})
        with store.db:
            store.save(r)
            store.save(Record(replace(self.obs, spot=110.)))
        restored = next(store.records("SPY", self.day))
        self.assertEqual(restored.obs.spot, 100.)
        for mode in MODES:
            self.assertEqual(restored.predictions[mode], r.predictions[mode])
            self.assertEqual(profile(restored, mode).rows, profile(r, mode).rows)
        with self.assertRaises(ValueError):
            store.save(Record(replace(self.obs, demo=True)))

    def test_ranges_and_targets(self):
        r = predict(self.obs, {})
        bins = profile(r, "range")
        self.assertEqual(bins.bounds, (98,101))
        self.assertIn((98,101), [(row.low,row.high) for row in bins.rows])
        self.assertEqual(profile(r, "range", method="custom", custom=(99,102)).bounds, (99,102))
        percentage = profile(r, "range", method="symmetric")
        self.assertGreater(len(percentage.rows), 5)
        self.assertTrue(all(abs(row.low+row.high-200)<1e-8 for row in percentage.rows))
        for mode in MODES:
            self.assertTrue(all(0 <= row.iv <= 1 and row.gex is None for row in profile(r, mode).rows))
