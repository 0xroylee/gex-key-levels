"""Exercise actual Tk bindings and the paced-worker handoff without any network."""
from datetime import UTC, datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import tkinter as tk
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

from gex.config import Settings
from gex.i18n import LOCALES
from gex.presentation import board_data, chart_geometry, dashboard_chart
from gex.providers import DemoProvider
from gex.ui import Viewer


class InteractiveTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.settings = Settings(Path(directory.name) / "config.json")
        self.settings.values.update(language="en", auto_refresh=False)
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(str(error))
        self.root.geometry("+12000+12000")

    def start(self):
        app = Viewer(self.root, self.settings, provider="demo", disable_cnn=True)
        self.addCleanup(app.close)
        return app

    def settle(self, app):
        deadline = monotonic() + 6
        while app.plan.active or app.resize_job:
            self.root.update()
            self.assertLess(monotonic(), deadline, "refresh or resize never settled")
            sleep(.002)
        self.root.update()

    def test_switch_during_startup_compare_and_cancel(self):
        source = DemoProvider()
        snapshot = source.snapshot
        entered, release = Event(), Event()
        calls = []

        def fetch(symbol, now, coverage):
            calls.append((symbol, coverage))
            if len(calls) == 1 or coverage == "all":
                entered.set()
                release.wait(4)
            return snapshot(symbol, now, coverage)

        with patch("gex.worker.make_provider", return_value=source), patch.object(source, "snapshot", side_effect=fetch):
            app = self.start()
            self.addCleanup(release.set)
            self.assertTrue(entered.wait(3))
            app.select("NVDA")
            release.set()
            self.settle(app)
            self.assertEqual(calls[:2], [("SPY", "near"), ("NVDA", "near")])
            self.assertCountEqual(calls, [(s, "near") for s in app.tiles])
            self.assertEqual(app.cards.keys(), app.tiles.keys())
            self.assertTrue(all(c["all"] is None for c in app.cards.values()))

            entered.clear()
            release.clear()
            app.compare_button.invoke()
            self.assertTrue(entered.wait(3))
            app.select("QQQ")
            release.set()
            self.settle(app)
            self.assertIsNone(app.cards["NVDA"]["all"])
            app.refresh()
            self.settle(app)
            self.assertEqual(calls[-1], ("QQQ", "near"))
            app.select("NVDA")
            self.settle(app)
            self.assertIsNotNone(app.cards["NVDA"]["all"])
            app.refresh()
            self.settle(app)
            self.assertEqual(calls[-2:], [("NVDA", "near"), ("NVDA", "all")])
            count = len(calls)
            app.select("SPY")
            app.select("NVDA")
            self.settle(app)
            self.assertEqual(len(calls), count)
            aggregate = app.cards["NVDA"]["all"]
            assert aggregate is not None
            app.expire_comparisons(aggregate["expires_at"])
            self.assertIsNone(app.cards["NVDA"]["all"])
            self.assertIn(app.t("chart.expired"), app.far.cget("text"))
            self.assertEqual(len(calls), count)
            app.compare_button.invoke()
            self.assertIsNone(app.cards["NVDA"]["all"])
            self.assertNotIn("comparing", json.loads(self.settings.path.read_text(encoding="utf-8")))

    def test_canvas_responsive_layout_reuse_and_export(self):
        app = self.start()
        self.settle(app)
        self.assertIsInstance(app.chart, tk.Canvas)
        self.assertEqual(len(app.chart.data), 1)
        self.assertFalse(app.tech.winfo_ismapped())
        app.info_button.invoke()
        self.root.update_idletasks()
        self.assertTrue(app.tech.winfo_ismapped())
        app.info_button.invoke()
        for compare in (False, True):
            if compare:
                app.compare_button.invoke()
                self.settle(app)
            path = self.settings.path.with_name(f"export-{compare}.png")
            with patch("gex.ui.filedialog.asksaveasfilename", return_value=str(path)), \
                    patch.object(app, "request") as request, \
                    patch("gex.ui.board.dashboard_chart", wraps=dashboard_chart) as export:
                app.export_button.invoke()
                request.assert_not_called()
                self.assertEqual(bool(export.call_args.args[0]["all"]), compare)
            with Image.open(path) as image:
                self.assertEqual(image.width, 2800)

        for width, height in ((900, 740), (1280, 740), (1512, 982)):
            self.root.geometry(f"{width}x{height}+12000+12000")
            for language, label in LOCALES.items():
                with self.subTest(width=width, language=language):
                    app.chosen_language.set(label)
                    app.change_language()
                    self.root.update_idletasks()
                    app.draw_chart()
                    self.assertGreater(app.chart.winfo_height(), 60)
                    split = app.chart.winfo_width() >= 900
                    self.assertEqual(len(app.chart.data), 2 if split else 1)
                    self.assertTrue(app.chart.find_withtag("bars"))
                    bars = app.chart.find_withtag("bars")
                    app.draw_chart()
                    self.assertEqual(app.chart.find_withtag("bars"), bars)
                    if not split:
                        app.chart_front.invoke()
                        self.assertEqual(app.tab, "front")
                        app.chart_full.invoke()
                        self.assertEqual(app.tab, "all")
                    self.assertTrue(app.chart_full.winfo_ismapped())
                    self.assertTrue(app.compare_button.winfo_ismapped())
                    self.assertTrue(app.refresh_button.winfo_ismapped())
                    self.assertFalse(any(app.chart.type(i) == "image" for i in app.chart.find_all()))

    def test_growth_removal_and_provider_reset(self):
        app = self.start()
        self.settle(app)
        original = set(app.tiles)
        for index in range(5):
            symbol = f"TEST{index}"
            app.add_value.set(symbol)
            app.add_symbol()
            app.toggle_comparison()
            app.remove_symbol(symbol)
        self.settle(app)
        self.assertEqual(set(app.cards), original)
        self.assertEqual(set(app.tiles), original)
        self.assertFalse(app.comparing)
        self.assertFalse(app.plan.pending)
        self.assertFalse(app.crowding.entries)
        app.set_provider("demo")
        self.assertFalse(app.cards)
        self.settle(app)
        self.assertEqual(set(app.cards), original)


class GeometryTests(TestCase):
    def test_signed_bars_reference_lines_and_put_call(self):
        demo = DemoProvider().snapshot("SPY", datetime(2026, 12, 9, 15, tzinfo=UTC), "all")
        card = board_data(demo, Settings("config.example.json").values["analysis"], True)
        whole = card["all"]
        assert whole is not None
        for panel in (card["front"], whole):
            panel["levels"] = [(600, -20), (610, 30), (615, 0), (900, 1000)]
            plot = chart_geometry(card, panel)
            self.assertEqual(plot.flip, 604)
            self.assertEqual(plot.spot, demo.spot)
            self.assertEqual([bar[:2] for bar in plot.bars], [(600, -20), (610, 30)])
            self.assertIsNotNone(panel["put_call"]["oi"])
            self.assertLess(plot.xmin, -20)
            self.assertGreater(plot.xmax, 30)
