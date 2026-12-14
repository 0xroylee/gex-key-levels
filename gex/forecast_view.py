"""Compact probability strip, shared-axis profile and historical inspection."""
from __future__ import annotations

from datetime import datetime
import math
from queue import Empty
import tkinter as tk
from tkinter import simpledialog, ttk
from time import time

from .charts import LevelChart, probability_text
from .collector import Timeline, Tracking, demo_record
from .config import normalize_symbol
from .history import MODES, Record, Score
from .model import NY
from .probability import Row, laws, price_bands, profile, walls

STEPS = ("auto", "0.5", "1", "2.5", "5", "10", "strike")


def price(value):
    if value is None:
        return "—"
    return f"{value:,.2f}".rstrip("0").rstrip(".")


def band(pair):
    return f"{price(pair[0])}–{price(pair[1])}" if pair else "—"


def et(epoch):
    return datetime.fromtimestamp(epoch, NY).strftime("%m-%d %H:%M")


def percent(value):
    return "—" if value is None else probability_text(value)


class ForecastPanel:
    def __init__(self, viewer):
        self.v = viewer
        self.mode = "close"
        self.step = "auto"
        self.method = "walls"
        self.reference = "spot"
        self.custom = None
        self.width_pct = 1.
        self.target = None
        self.timeline: Timeline | None = None
        self.popup = None
        self.index = None
        self.requested_day = ""
        self.symbol = None
        self.demo = None
        self.last_minute = 0
        self.current: Record | None = None

    def sync(self, manual=False):
        v = self.v
        if self.symbol != v.selected:
            self.symbol = v.selected
            self.timeline = self.current = self.demo = None
            self.custom = self.target = self.index = None
            self.reference, self.method, self.requested_day = "spot", "walls", ""
        collector = v.worker.collector
        if not v.selected or v.provider != "yahoo" or not v.config["yahoo"]["allow_network"]:
            collector.set_context(None)
            self.timeline = None
            return
        context = Tracking(v.selected, tuple(v.config["tracking"]), v.settings.data_dir,
                           v.config["auto_refresh"], manual, self.requested_day)
        if context != collector.context or manual:
            collector.set_context(context)

    def edit_tracking(self):
        v = self.v
        t = v.t
        value = simpledialog.askstring(t("p.tracking"), t("p.symbols"), parent=v.window,
                                       initialvalue=", ".join(v.config["tracking"]))
        if value is None:
            return
        try:
            symbols = [normalize_symbol(s) for s in value.split(",") if s.strip()]
        except ValueError:
            v.set_status("error.symbol", v.colors.gold)
            return
        v.config["tracking"] = list(dict.fromkeys(symbols))
        v.persist()
        self.sync()

    def tick(self):
        collector = self.v.worker.collector
        try:
            result = collector.output.get_nowait()
        except Empty:
            result = None
        if result and result.context is collector.context:
            self.timeline = result
            self.v.draw_chart()
        elif self.timeline and self.last_minute != int(time() // 60):
            self.v.draw_chart()

    def build(self, parent):
        v, c, t = self.v, self.v.colors, self.v.t
        style = ttk.Style(v.window)
        style.configure("Forecast.TCombobox", background=c.raised, foreground=c.text,
                        arrowcolor=c.muted, bordercolor=c.rule, padding=4, fieldbackground=c.raised)
        style.map("Forecast.TCombobox", fieldbackground=[("readonly", c.raised)],
                  foreground=[("readonly", c.text)], selectbackground=[("readonly", c.raised)],
                  selectforeground=[("readonly", c.text)])
        self.strip = tk.Frame(parent, bg=c.panel)
        self.strip.pack(fill="x", pady=(0, 4))
        self.expand = v.button(self.strip, t("p.prob") + " ↗", self.open)
        self.expand.pack(side="right")
        self.mode_box = self.choice(self.strip, MODES, "mode", 9)
        self.step_box = self.choice(self.strip, STEPS, "step", 7)
        self.caption = v.label(self.strip, size=10, fg=c.muted, justify="left")
        self.caption.pack(side="left", fill="x", expand=True)
        self.metrics = v.label(parent, size=10, bold=True, justify="left")
        self.metrics.pack(fill="x", pady=(0, 4))
        parent.bind("<Configure>", self.wrap)
        if self.popup and self.popup.winfo_exists():
            self.popup.destroy()
            self.popup = None
            self.open()

    def wrap(self, event):
        reserved = sum(w.winfo_reqwidth() for w in (self.expand, self.mode_box, self.step_box))
        self.caption.configure(wraplength=max(140, event.width-reserved-25))
        self.metrics.configure(wraplength=max(200, event.width-12))

    def choice(self, parent, options, attr, width):
        labels = [self.v.t("p." + k) if k[0].isalpha() else "$" + k for k in options]
        widget = ttk.Combobox(parent, values=labels, width=width, state="readonly", style="Forecast.TCombobox")
        widget.current(options.index(getattr(self, attr)))
        widget.pack(side="right" if parent is self.strip else "left", padx=3)

        def changed(_event):
            setattr(self, attr, options[widget.current()])
            if attr == "method" and self.method == "symmetric":
                self.custom = None
            self.v.draw_chart()

        widget.bind("<<ComboboxSelected>>", changed)
        return widget

    def active(self, card):
        if card and card["provider"] == "demo":
            if self.demo is None or self.demo[0] != card["captured"]:
                self.demo = card["captured"], demo_record(card)
            return self.demo[1]
        if self.timeline and self.timeline.records and not self.requested_day:
            return self.timeline.records[-1]
        return None

    def summary(self, record):
        t = self.v.t
        obs = record.obs
        base, fitted = laws(record, "close")
        model = fitted or base
        bands = price_bands(obs, self.step)
        best = max(bands, key=lambda b: model.band(*b[:2]), default=None)
        likely = f"{band(best)} ({percent(model.band(*best[:2]))})" if best else "—"
        gex = walls(obs)
        base_range, fitted_range = laws(record, "range")
        stay = (fitted_range or base_range).stay(*gex) if gex else None
        down = model.below(obs.spot)
        return "    ·    ".join((f'{t("p.peak")} {likely}', f'68% {band(model.central())}',
                                f'↑ {percent(1-down)}  ↓ {percent(down)}', f'GEX {t("p.stay")} {percent(stay)}'))

    def status(self, record):
        t = self.v.t
        o = record.obs
        phase = o.phase
        if not o.demo:
            if time() >= o.closing:
                phase = "review"
            elif self.requested_day or self.index is not None:
                phase = "replay"
            elif (self.timeline and self.timeline.error) or (time() >= o.opening and
                                                            (time()-o.at > 360 or time()-o.quote > 900)):
                phase = "stale"
        source = "0DTE" if o.expiry == o.day else t("p.weekly")
        model = "IV + GEX" if laws(record, self.mode)[1] else "IV"
        left = max(0, (o.closing - max(o.at, o.opening)) // 60)
        return f'{t("p."+phase)} · {et(o.at)} ET · {left//60}h {left%60:02d}m · {model} {o.iv:.1%} · {source}'

    def draw(self, card, compare):
        t = self.v.t
        self.last_minute = int(time() // 60)
        self.current = self.active(card)
        record = self.current
        self.mode_box.current(MODES.index(self.mode))
        self.step_box.current(STEPS.index(self.step))
        self.caption.configure(text=self.status(record) if record else t("p.unavailable"))
        self.metrics.configure(text=self.summary(record) if record else "")
        if self.popup and self.popup.winfo_exists():
            self.render()
        if not record or compare or not card or not card["front"]["levels"]:
            return None
        if not record.obs.demo and (record.obs.closing <= time() or self.timeline and self.timeline.error
                                    or time() >= record.obs.opening and
                                    (time()-record.obs.at > 360 or time()-record.obs.quote > 900)):
            return None
        return self.distribution(record)

    def distribution(self, record):
        custom = self.custom
        if self.method == "symmetric":
            spot = record.obs.spot
            custom = (spot*(1-self.width_pct/100), spot*(1+self.width_pct/100))
        return profile(record, self.mode, self.step, self.method, custom)

    def bind(self, chart):
        chart.bind("<Motion>", lambda event: self.hover(chart, event))
        chart.bind("<Leave>", lambda _: self.clear_hover(chart))
        chart.bind("<Button-1>", lambda event: self.pick(chart, event))

    def clear_hover(self, chart):
        if chart is self.v.chart:
            self.caption.configure(text=self.status(self.current) if self.current else self.v.t("p.unavailable"))
        else:
            self.hint.configure(text=self.legend())

    def legend(self):
        data = self.plot.profile
        validated = data and any(row.gex is not None for row in data.rows)
        return self.v.t("p.hint" if validated else "p.iv_hint")

    def hover(self, chart, event):
        row = chart.hit(event)
        if row is None or chart.profile is None:
            return
        if isinstance(row, Row):
            text = price(row.price) if self.mode == "touch" else band((row.low, row.high))
            text += f" · IV {row.iv:.2%}"
            if row.gex is not None:
                text += f" · GEX {row.gex:.2%} ({(row.gex-row.iv)*100:+.2f} pp)"
            score = chart.profile.record.scores.get(self.mode, Score())
            text += " · " + self.v.t("p.valid" if row.gex is not None else "p.learning") + f" ({score.tested})"
        else:
            text = price(row)
        (self.caption if chart is self.v.chart else self.hint).configure(text=text)

    def pick(self, chart, event):
        row = chart.hit(event)
        if row is None or chart.profile is None:
            return
        o = chart.profile.record.obs
        if isinstance(row, Row) and self.mode == "range":
            self.custom = (row.low, row.high)
            self.method = "custom"
        else:
            value = row.price if isinstance(row, Row) else row
            if value <= 0:
                return
            self.target, self.reference = value, "custom"
            if self.mode == "range" and value != o.spot:
                lo, hi = self.custom or walls(o) or laws(chart.profile.record, "close")[0].central()
                self.custom = (value, hi) if value < o.spot else (lo, value)
                self.method = "custom"
        self.open()
        self.v.draw_chart()

    def open(self):
        if self.popup and self.popup.winfo_exists():
            self.popup.lift()
            return
        v, c, t = self.v, self.v.colors, self.v.t
        self.popup = tk.Toplevel(v.window, bg=c.panel)
        self.popup.title(t("p.prob"))
        self.popup.geometry(f"{min(1160,v.window.winfo_screenwidth()-50)}x{min(820,v.window.winfo_screenheight()-90)}")
        self.popup.minsize(820, 600)
        self.popup.protocol("WM_DELETE_WINDOW", self.close)
        self.popup.bind("<Escape>", lambda _: self.close())
        body = tk.Frame(self.popup, bg=c.panel)
        body.pack(fill="both", expand=True, padx=16, pady=12)
        self.heading = v.label(body, size=13, bold=True)
        self.heading.pack(fill="x")
        controls = tk.Frame(body, bg=c.panel)
        controls.pack(fill="x", pady=6)
        self.exp_mode = self.choice(controls, MODES, "mode", 10)
        self.exp_step = self.choice(controls, STEPS, "step", 8)
        self.range_choice = self.choice(controls, ("walls", "symmetric", "custom"), "method", 12)
        self.ref_choice = self.choice(controls, ("spot", "previous", "open", "custom"), "reference", 12)
        self.input_button = v.button(controls, t("p.edit"), self.edit)
        self.input_button.pack(side="left", padx=4)
        self.day = ttk.Combobox(controls, state="readonly", width=12, style="Forecast.TCombobox")
        self.day.pack(side="right")
        self.day.bind("<<ComboboxSelected>>", self.select_day)
        self.detail = v.label(body, size=10, justify="left")
        self.detail.pack(fill="x")
        self.hint = v.label(body, t("p.hint"), 10, fg=c.blue)
        self.hint.pack(fill="x", pady=4)
        self.plot = LevelChart(body, c, v.font)
        self.plot.expanded = True
        self.plot.pack(fill="both", expand=True)
        self.plot.bind("<Configure>", lambda _: self.plot.redraw())
        self.bind(self.plot)
        self.stats = v.label(body, size=10, fg=c.muted, justify="left")
        self.stats.pack(fill="x", pady=5)
        self.trend = tk.Canvas(body, height=52, highlightthickness=0, bg=c.raised)
        self.trend.pack(fill="x")
        self.trend.bind("<Configure>", lambda _: self.draw_trend())
        bottom = tk.Frame(body, bg=c.panel)
        bottom.pack(fill="x", pady=(5, 0))
        self.stamp = v.label(bottom, size=10)
        self.stamp.pack(side="left")
        v.button(bottom, t("p.latest"), self.live).pack(side="right")
        self.updating = True
        self.slider = ttk.Scale(bottom, from_=0, to=1, command=self.seek)
        self.slider.pack(fill="x", expand=True, padx=10)
        body.bind("<Configure>", lambda e: self.wrap_detail(e.width))
        self.render()

    def wrap_detail(self, width):
        for label in (self.detail, self.stats, self.hint, self.heading):
            label.configure(wraplength=max(400, width-8))

    def close(self):
        if self.popup is None:
            return
        self.popup.destroy()
        self.popup = None
        self.live()

    def live(self):
        self.requested_day = ""
        self.index = None
        self.sync()
        self.v.draw_chart()

    def select_day(self, _event):
        self.requested_day = self.day.get()
        self.index = None
        self.timeline = None
        self.sync()
        self.v.draw_chart()

    def series(self) -> list[Record]:
        if self.current and self.current.obs.demo:
            return [self.current]
        return self.timeline.records if self.timeline else []

    def seek(self, value):
        rows = self.series()
        if rows and not self.updating:
            self.index = max(0, min(len(rows)-1, round(float(value))))
            self.render()

    def edit(self):
        t = self.v.t
        rows = self.series()
        if not rows:
            return
        obs = rows[self.index if self.index is not None else -1].obs
        if self.mode == "range":
            hint = t("p.bounds") if self.method != "symmetric" else t("p.percent")
        else:
            hint = t("p.target")
        value = simpledialog.askstring(t("p.edit"), hint, parent=self.popup)
        if value is None:
            return
        try:
            numbers = [float(v.strip()) for v in value.split(",")]
            if not all(0 < v < 1e10 and math.isfinite(v) for v in numbers):
                raise ValueError
            if self.mode == "range":
                if self.method == "symmetric":
                    pct, = numbers
                    lo, hi = obs.spot*(1-pct/100), obs.spot*(1+pct/100)
                else:
                    lo, hi = numbers
                if not 0 < lo < obs.spot < hi:
                    raise ValueError
                self.custom = lo, hi
                if self.method == "symmetric":
                    self.width_pct = numbers[0]
                else:
                    self.method = "custom"
            else:
                self.target, = numbers
                self.reference = "custom"
        except ValueError:
            self.hint.configure(text=t("p.invalid"))
            return
        self.v.draw_chart()

    def render(self):
        t = self.v.t
        rows = self.series()
        self.updating = True
        idx = min(self.index, len(rows)-1) if self.index is not None else len(rows)-1
        self.slider.configure(to=max(1, len(rows)-1), state="normal" if len(rows)>1 else "disabled")
        self.slider.set(max(idx, 0))
        self.updating = False
        days = self.timeline.days if self.timeline else []
        self.day.configure(values=days)
        self.day.set(self.requested_day or (rows[-1].obs.day if rows else ""))
        self.exp_mode.current(MODES.index(self.mode))
        self.exp_step.current(STEPS.index(self.step))
        self.range_choice.current(("walls", "symmetric", "custom").index(self.method))
        self.ref_choice.current(("spot", "previous", "open", "custom").index(self.reference))
        if not rows:
            self.heading.configure(text=f'{self.symbol or ""} · {t("p.unavailable")}')
            self.plot.show(None, ("front",), t("p.no_history"))
            for label in (self.detail, self.stats, self.stamp, self.hint):
                label.configure(text="")
            self.trend.delete("all")
            return
        record = rows[idx]
        obs = record.obs
        data = self.distribution(record)
        self.plot.show(None, (), t("p.unavailable"), data)
        self.heading.configure(text=f"{obs.symbol}   {price(obs.spot)}   ·   {self.status(record)}")
        close, touch, stay = [adj or base for base, adj in (laws(record, key) for key in MODES)]
        ref = {"spot": obs.spot, "previous": obs.previous, "open": obs.first, "custom": self.target}[self.reference]
        lines = [self.summary(record)]
        direction = f'{t("p."+self.reference)} {price(ref)}'
        if ref and ref > 0:
            p = close.below(ref)
            direction += f' ({ref / obs.spot-1:+.2%})   ↑ {percent(1-p)}   ↓ {percent(p)}   {t("p.touch")} {percent(touch.touch(ref))}'
        lines.append(f"95% {band(close.central(.95))}    ·    {direction}")
        if data.bounds:
            lo, hi = data.bounds
            lines.append(f'{band(data.bounds)}   {t("p.stay")} {percent(stay.stay(lo, hi))}    '
                         f'{t("p.touch")} ↑ {percent(touch.touch(hi))}   ↓ {percent(touch.touch(lo))}')
        if self.timeline and self.timeline.results:
            result = self.timeline.results[idx]
            actual = f'{t("p.actual")} {price(result.close)}   ·   {t("p.range")} {band((result.low, result.high))}'
            if result.close is not None:
                a, b = close.central()
                actual += "   68% " + ("✓" if a <= result.close <= b else "×")
            if data.bounds and result.high is not None and result.low is not None:
                a, b = data.bounds
                actual += f'   {t("p.stay")} ' + ("✓" if a < result.low and b > result.high else "×")
                actual += f'   ↑ {"✓" if result.high >= b else "×"}    ↓ {"✓" if result.low <= a else "×"}'
            lines.append(actual)
        self.detail.configure(text="\n".join(lines))
        self.hint.configure(text=self.legend())
        info = []
        for key in MODES:
            s = record.scores.get(key, Score())
            state = t("p.valid" if laws(record, key)[1] else "p.learning")
            info.append(f'{t("p."+key)} {state} ({s.tested}/{s.days})')
        s = record.scores.get(self.mode, Score())
        extra = f'{et(obs.closing)} ET · IV {obs.expiry} · {t("p.quote")} {et(obs.quote)} ET · {t("p.model")}'
        if s.candidate is not None:
            extra += f'   Brier IV {s.baseline:.3f} / GEX {s.candidate:.3f}   ECE {percent(s.calibration)}'
        if self.mode == "close" and data.rows:
            extra += f'   {t("p.tails")} {percent(1-sum(r.value for r in data.rows))}'
        self.stats.configure(text="    ·    ".join(info) + "\n" + extra)
        change = ""
        if idx:
            prev = rows[idx-1]
            a, b = laws(prev, "close")
            change = f'    Δ ↑ {( (b or a).below(prev.obs.spot) - close.below(obs.spot))*100:+.1f} pp'
        self.stamp.configure(text=f'{et(obs.at)} ET · {idx+1}/{len(rows)}{change}')
        self.draw_trend()

    def draw_trend(self):
        rows = self.series()
        canvas, c = self.trend, self.v.colors
        canvas.delete("all")
        if not rows:
            return
        intervals = [(adj or base).central() for base, adj in (laws(r, "close") for r in rows)]
        low = min(lo for lo, _ in intervals)
        high = max(hi for _, hi in intervals)
        width = max(1, canvas.winfo_width()-12)
        start, end = rows[0].obs.at, rows[-1].obs.at
        selected = self.index if self.index is not None else len(rows)-1
        for i, (record, (a, b)) in enumerate(zip(rows, intervals)):
            x = 6 + width * (record.obs.at-start)/max(1, end-start)
            def y(p):
                return 48 - (p-low) * 44/(high-low)
            canvas.create_line(x, y(a), x, y(b), width=3, fill=c.blue if selected == i else c.border)
            cy = y(record.obs.spot)
            canvas.create_oval(x-2, cy-2, x+2, cy+2, outline="", fill=c.gold)
