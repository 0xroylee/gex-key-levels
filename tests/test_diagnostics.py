from datetime import datetime
from pathlib import Path
from email.message import Message
import socket
import ssl
from tempfile import TemporaryDirectory
from threading import Event
import tkinter as tk
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from gex import diagnostics as d
from gex.config import Settings
from gex.i18n import LOCALES, Translator
from gex.model import NY
from gex.providers import ProviderError
from gex.ui import Viewer


NOW = datetime(2026, 12, 13, 10, tzinfo=NY)


class NetworkTests(TestCase):
    def test_weekend_still_checks_chain_and_respects_settings(self):
        with TemporaryDirectory() as folder:
            config = Settings(Path(folder) / "config.json").values
        jobs = d.checks(config, "yahoo", True, NOW)
        self.assertEqual(jobs["diag.market"]().key, "diag.weekend")
        self.assertIn("diag.chain", jobs)
        self.assertIn("CNN", jobs)
        self.assertEqual(set(d.checks(config, "demo", True, NOW)), {"diag.market", "diag.proxy"})
        config["yahoo"]["allow_network"] = False
        disabled = d.checks(config, "yahoo", False, NOW)
        self.assertNotIn("CNN", disabled)
        self.assertFalse(any(key.startswith("Yahoo") or key in {"diag.chain", "diag.stats"} for key in disabled))

    def test_session_boundaries_and_holidays(self):
        opening = NOW.replace(day=14, hour=9, minute=30)
        closing = opening.replace(hour=13, minute=0)
        with patch.object(d, "market_session", return_value=(opening, closing)):
            self.assertEqual(d.market_state(opening), "diag.open")
            self.assertEqual(d.market_state(closing), "diag.closed")
        with patch.object(d, "market_session", return_value=None):
            self.assertEqual(d.market_state(opening), "diag.holiday")

    def test_provider_causes_and_http_failures(self):
        errors = [
            (TimeoutError(), "diag.timeout"),
            (URLError(socket.gaierror()), "diag.dns"),
            (ssl.SSLError("test"), "diag.ssl"),
            (HTTPError("", 429, "", Message(), None), "diag.rate"),
            (HTTPError("", 407, "", Message(), None), "diag.proxy_error"),
            (HTTPError("", 403, "", Message(), None), "diag.http"),
            (ProviderError("error.yahoo_rate"), "diag.rate"),
            (ValueError("missing"), "diag.invalid"),
        ]
        for cause, expected in errors:
            with self.subTest(expected=expected):
                outer = ProviderError("error.yahoo_unavailable")
                outer.__cause__ = cause
                self.assertEqual(d.failure(outer).key, expected)

    def test_no_proxy_credentials_urls_or_raw_errors_in_localized_reports(self):
        private = "http://user:secret@proxy.invalid:8123/token?key=private"
        with patch.object(d, "getproxies", return_value={"https":private, "no":"internal.example"}):
            proxy = d.probe(d.proxy_state)
        self.assertEqual(proxy.detail, "HTTPS")
        failure = d.probe(Mock(side_effect=TimeoutError(private)))
        self.assertEqual(failure.detail.key, "diag.timeout")
        results = {"diag.proxy":proxy, "diag.chain":failure}
        for os_name, architecture in (("Darwin","arm64"), ("Darwin","x86_64"), ("Windows","AMD64")):
            with patch.object(d.platform, "system", return_value=os_name), \
                    patch.object(d.platform, "machine", return_value=architecture):
                for locale in LOCALES:
                    report = "\n".join(line for _, line in d.report_lines(Translator(locale), NOW, "yahoo", results))
                    self.assertIn(architecture, report)
                    self.assertIn("macOS" if os_name == "Darwin" else os_name, report)
                    for token in ("secret", "proxy.invalid", "internal.example", "8123", "diag."):
                        self.assertNotIn(token, report)

    def test_timeout_is_final_and_does_not_block_other_results(self):
        gate = Event()
        try:
            scan = d.Scan({"slow":gate.wait, "fast":lambda: "ok"}, timeout=25)
            item = scan.events.get(timeout=3)
            self.assertEqual(item[0], "fast")
            scan.events.put(item)
            scan.poll()
            assert scan.results["fast"] is not None
            self.assertTrue(scan.results["fast"].success)
            self.assertFalse(scan.done)
            with patch.object(d, "monotonic", return_value=scan.deadline):
                scan.poll()
            self.assertTrue(scan.done)
            gate.set()
            scan.events.put(scan.events.get(timeout=3))
            scan.poll()
            assert scan.results["slow"] is not None
            self.assertEqual(scan.results["slow"].detail.key, "diag.timeout")
        finally:
            gate.set()

    def test_chain_requires_usable_levels(self):
        with patch.object(d, "YahooProvider") as factory, patch.object(d, "scope", return_value={"levels":[]}):
            provider = factory.return_value
            result = d.probe(lambda: d.check_chain({"yahoo":{}, "analysis":{}}))
            self.assertFalse(result.success)
            provider.close.assert_called_once()

    def test_copy_visible_report_and_retheme(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        root.geometry("+12000+12000")
        with TemporaryDirectory() as folder, patch.object(Viewer, "request"), patch.object(Viewer, "tick"):
            settings = Settings(Path(folder) / "config.json")
            settings.values.update(language="zh-CN", watchlist=["SPY"], selected_symbol="SPY")
            app = Viewer(root, settings, provider="demo", disable_cnn=True)
            try:
                panel = app.diagnostics
                panel.open()
                assert panel.dialog is not None and panel.scan is not None
                panel.dialog.geometry("+12000+12000")
                for _ in panel.scan.results:
                    name, result = panel.scan.events.get(timeout=3)
                    panel.scan.results[name] = result
                panel.paint()
                with patch.object(root, "clipboard_clear"), patch.object(root, "clipboard_append") as copy:
                    panel.copy.invoke()
                    copy.assert_called_once_with(panel.body.get("1.0", "end-1c").strip())
                    self.assertIn("GEX v", copy.call_args.args[0])
                app.toggle_theme()
                self.assertEqual(panel.body.cget("bg"), app.colors.panel)
                root.geometry("900x740+12000+12000")
                for language, label in LOCALES.items():
                    app.chosen_language.set(label)
                    app.change_language()
                    root.update_idletasks()
                    localized = Translator(language)
                    self.assertEqual(panel.copy.cget("text"), localized("diag.copy"))
                    self.assertEqual(app.more_menu.entrycget(app.diagnostic_index, "label"), localized("diag.title"))
            finally:
                app.close()
