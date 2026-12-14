"""Run with python -m benchmarks.dashboard on a Mac with Tk. No network or user preferences."""
from datetime import UTC, datetime, timedelta
import argparse
import gc
from pathlib import Path
from statistics import median, quantiles
from subprocess import check_output
from tempfile import TemporaryDirectory
from time import perf_counter
import os
import sys
import tkinter as tk
from unittest.mock import patch

from gex.config import Settings
from gex.presentation import board_data
from gex.providers import DemoProvider
from gex.ui import Viewer


def rss():
    gc.collect()
    return round(int(check_output(["ps", "-o", "rss=", "-p", str(os.getpid())])) / 1024, 1)


def measure(label, count, action):
    durations = []
    for i in range(count):
        start = perf_counter()
        action(i)
        durations.append((perf_counter() - start) * 1000)
    p95 = quantiles(durations, n=20, method="inclusive")[18] if count > 1 else durations[0]
    print(f"{label}  n={count}  median={median(durations):.2f} ms  p95={p95:.2f} ms  RSS={rss()} MiB")


def benchmark(folder, probability=False):
    settings = Settings(Path(folder) / "config.json")
    symbols = settings.values["watchlist"] + [f"DEMO{i}" for i in range(13)]
    settings.values.update(watchlist=symbols, language="en")
    root = tk.Tk()
    demo = DemoProvider()
    start = datetime(2026, 12, 9, 15, tzinfo=UTC)
    analysis = settings.values["analysis"]
    with patch.object(Viewer, "request"):
        app = Viewer(root, settings, provider="demo", disable_cnn=True)
    try:
        root.geometry("1280x740+12000+12000")
        root.update()
        print(f"Python {sys.version.split()[0]}  Tk {tk.TkVersion}  chart {app.chart.winfo_width()}×{app.chart.winfo_height()}")
        # Both panels for each symbol, matching the old renderer's 20-chart workload.
        def refresh(i):
            for symbol in symbols:
                snapshot = demo.snapshot(symbol, start + timedelta(seconds=i), "all")
                app.cards[symbol] = board_data(snapshot, analysis, True)

        def switch(i):
            app.select(symbols[i % len(symbols)])
            root.update()

        refresh(0)
        if not probability:
            app.comparing.update(symbols)
        with patch.object(app, "request", lambda *args: None):
            measure("First chart", 1, lambda _: app.paint_panel())
            measure("Warm panel", 100, lambda _: app.paint_panel())
            measure("20 symbols", 20, switch)
            measure("Cached switch", 1000, switch)
            for batch in range(4):
                measure(f"Refresh {batch + 1}/4", 25, lambda i: (refresh(batch * 25 + i), switch(i)))
        assert "matplotlib" not in sys.modules
    finally:
        app.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--probability", action="store_true", help="Use probability and GEX together")
    with TemporaryDirectory() as directory:
        benchmark(directory, parser.parse_args().probability)
