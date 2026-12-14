import json
from contextlib import closing
from dataclasses import asdict
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import pandas as pd

from gex.config import Settings
from gex.history import History, Record, horizon, import_history, observe, outcome, session
from gex.model import NY
from gex.providers import YahooProvider


class HistoryTests(TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 9, 15, 58, tzinfo=NY)
        settings = Settings("config.example.json").values
        self.analysis = settings["analysis"]
        self.ticker = Mock(options=["2026-12-09", "2026-12-10", "2026-12-11"])
        raw = Mock(underlying={"regularMarketPrice": 100, "regularMarketTime": self.now.timestamp()})
        raw.calls = raw.puts = pd.DataFrame([{"strike": 100, "impliedVolatility": .25, "openInterest": 20}])
        self.ticker.option_chain.return_value = raw
        self.provider = YahooProvider(settings["yahoo"], self.analysis, lambda symbol: self.ticker)
        self.target = horizon(self.now)

    def snapshot(self):
        with patch("gex.providers.yahoo.sleep"):
            return self.provider.forecast_snapshot("SPY", self.now, (self.target.day, self.target.weekly))

    def test_session_clock_and_short_week(self):
        self.assertEqual(session(date(2026, 12, 21)).weekly, date(2026, 12, 24))
        self.assertEqual(datetime.fromtimestamp(session(date(2026, 11, 27)).closing, NY).hour, 13)
        self.assertEqual(horizon(datetime(2026, 11, 27, 13, tzinfo=NY)).day, date(2026, 11, 30))

    def test_only_target_expiries_and_usable_iv(self):
        snap = self.snapshot()
        self.assertEqual(snap.loaded, (self.target.day, self.target.weekly))
        self.assertEqual(self.ticker.option_chain.call_count, 2)
        self.snapshot()
        self.assertEqual(self.ticker.option_chain.call_count, 2)
        obs = observe(snap, self.target, self.now, self.analysis)
        assert obs
        self.assertEqual(obs.expiry, "2026-12-09")
        snap.iv_samples.pop(self.target.day)
        weekly = observe(snap, self.target, self.now, self.analysis)
        assert weekly
        self.assertEqual(weekly.expiry, "2026-12-11")
        snap.quote_at = self.now - timedelta(hours=1)
        self.assertIsNone(observe(snap, self.target, self.now, self.analysis))
        snap.quote_at = self.now
        snap.iv_samples.clear()
        self.assertIsNone(observe(snap, self.target, self.now, self.analysis))

    def test_atomic_import_deduplication_and_incomplete_outcomes(self):
        obs = observe(self.snapshot(), self.target, self.now, self.analysis)
        assert obs
        now = obs.closing + 60
        with TemporaryDirectory() as folder:
            path = Path(folder) / "sample.jsonl"
            lines = [json.dumps({"observation": asdict(obs)}),
                     json.dumps({"symbol": "SPY", "minute": [obs.closing - 60, 100, 102, 99, 101]})]
            path.write_text("\n".join([*lines, "{}"]))
            with self.assertRaises(ValueError):
                import_history(path, path.parent, now)
            path.write_text("\n".join(lines))
            self.assertEqual(import_history(path, path.parent, now), 2)
            self.assertEqual(import_history(path, path.parent, now), 0)
            with closing(History(path.parent)) as store:
                self.assertEqual(store.days("SPY"), [obs.day])
                self.assertEqual(next(store.records("SPY", obs.day)).obs.spot, 100)
                result = outcome(obs, store.bars(obs))
                self.assertEqual(result.close, 101)
                self.assertIsNone(result.high)
                store.prices("SPY", [(obs.at, 99, 103, 98, 101)], now)
                self.assertEqual(outcome(obs, store.bars(obs)).high, 103)
