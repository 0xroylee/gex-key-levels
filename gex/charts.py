"""Native charts in logical Tk pixels. Only the Tk thread owns canvas items."""
from __future__ import annotations

import math
import tkinter as tk
from tkinter import font as tkfont

from .presentation import BoardCard, ChartGeometry, chart_geometry, display_level, level_text
from .theme import Palette


def ticks(low: float, high: float, count: int):
    step = (high - low) / max(count, 1)
    unit = 10 ** math.floor(math.log10(step))
    step = next(n * unit for n in (1, 2, 2.5, 5, 10) if n * unit >= step)
    return [i * step for i in range(math.ceil(low / step), math.floor(high / step) + 1)]


class LevelChart(tk.Canvas):
    def __init__(self, parent, colors: Palette, family: str):
        super().__init__(parent, bg=colors.panel, highlightthickness=0, width=1, height=1)
        self.colors = colors
        self.axis = tkfont.Font(self, family=family, size=10)
        self.label = tkfont.Font(self, family=family, size=11, weight="bold")
        self.items: dict[tuple[str, int], int] = {}
        self.counts: dict[str, int] = {}
        self.data: list[ChartGeometry | None] = []
        self.empty = ""

    def item(self, layer, create, coords, **options):
        index = self.counts.get(layer, 0)
        self.counts[layer] = index + 1
        key = layer, index
        existing = self.items.get(key)
        if existing is None:
            self.items[key] = create(*coords, tags=(layer,), **options)
        else:
            self.coords(existing, *coords)
            self.itemconfigure(existing, **options)

    def show(self, card: BoardCard | None, scopes: tuple[str, ...], empty: str):
        self.empty = empty
        self.data = []
        for key in scopes:
            panel = card.get(key) if card else None
            self.data.append(chart_geometry(card, panel) if card and panel and panel["levels"] else None)
        self.redraw()

    def redraw(self):
        width, height = self.winfo_width(), self.winfo_height()
        if width < 100 or height < 60 or not self.data:
            return
        self.counts.clear()
        span = width / len(self.data)
        for i, plot in enumerate(self.data):
            if plot is None:
                self.item("empty", self.create_text, ((i + .5) * span, height / 2),
                          text=self.empty, fill=self.colors.muted, font=self.label, width=span - 20)
            else:
                self.draw_panel(plot, i * span, span, height)
        for layer, index in list(self.items):
            if index >= self.counts.get(layer, 0):
                self.delete(self.items.pop((layer, index)))
        for layer in ("bars", "reference", "leader", "background", "label"):
            self.tag_raise(layer)

    def draw_panel(self, plot: ChartGeometry, offset: float, width: float, height: int):
        c = self.colors
        axis_height = self.axis.metrics("linespace")
        top, bottom = 12, height - axis_height - 10
        levels = ticks(plot.low, plot.high, min(8, int((bottom - top) / (axis_height + 14))))
        gutter = max((self.axis.measure(display_level(k)) for k in levels), default=40) + 16
        left, right = offset + gutter, offset + width - 22
        scale = (bottom - top) / (plot.high - plot.low)

        def x(value):
            return left + (value - plot.xmin) * (right - left) / (plot.xmax - plot.xmin)

        def y(strike):
            return top + (plot.high - strike) * scale

        for k in levels:
            self.item("axis", self.create_text, (left - 9, y(k)), text=display_level(k),
                      anchor="e", font=self.axis, fill=c.muted)
        for v in ticks(plot.xmin, plot.xmax, min(8, int(width / 95))):
            self.item("grid", self.create_line, (x(v), top, x(v), bottom),
                      fill=c.grid if v else c.border)
            text = f"{v:,.3g}M" if v else "0"
            self.item("axis", self.create_text, (x(v), bottom + 5), text=text,
                      anchor="n", font=self.axis, fill=c.muted)
        for strike, value, size in plot.bars:
            half = max(.5, size * scale / 2)
            self.item("bars", self.create_rectangle, (x(0), y(strike) - half, x(value), y(strike) + half),
                      outline="", fill=c.up if value > 0 else c.down)
        blocked = []
        for price, color, dash in ((plot.spot, c.blue, (6, 4)), (plot.flip, c.gold, (2, 3))):
            if price is not None:
                self.item("reference", self.create_line, (left, y(price), right, y(price)),
                          fill=color, width=2, dash=dash)
                blocked.append(y(price))
        line = self.label.metrics("linespace") + 3
        for (strike, value), position in plot.labels:
            text = level_text((strike, value))
            size = self.label.measure(text)
            if size > right - left:
                continue
            anchor = x(value) + 5 if value > 0 else x(value) - size - 5
            tx = min(max(left + 3, anchor), right - size - 3)
            ty = y(position)
            if any(abs(ty - prior) < line * .55 for prior in blocked):
                continue
            blocked.extend([ty - line * .45, ty + line * .45])
            self.item("leader", self.create_line, (x(value), y(strike), tx if value > 0 else tx + size, ty),
                      fill=c.muted)
            self.item("background", self.create_rectangle, (tx - 2, ty - line / 2, tx + size + 2, ty + line / 2),
                      fill=c.label_bg, outline="")
            self.item("label", self.create_text, (tx, ty), text=text, font=self.label, anchor="w",
                      fill=c.up_text if value > 0 else c.down_text)


def trend_chart(parent, history, colors, family):
    """Draw one point per reported session, with dates and a percentage scale."""
    canvas = tk.Canvas(parent, width=540, height=185, bg=colors.card, highlightthickness=0)
    values = [row[1] for row in history]
    low, high = min(values) - 1, max(values) + 1
    font = (family, 10)

    def draw(event):
        canvas.delete("all")
        width = max(100, event.width - 84)

        def y(value):
            return 155 - 143 * (value - low) / (high - low)

        for v in ticks(low, high, 4):
            canvas.create_line(52, y(v), 52 + width, y(v), fill=colors.grid)
            canvas.create_text(45, y(v), text=f"{v:g}%", font=font, fill=colors.muted, anchor="e")
        points = []
        for i, (day, value) in enumerate(history):
            x = 52 + width * i / max(1, len(values) - 1)
            cy = y(value)
            points.extend((x, cy))
            canvas.create_oval(x - 2, cy - 2, x + 2, cy + 2, fill=colors.blue, outline="")
            if i in {0, len(values) // 2, len(values) - 1}:
                canvas.create_text(x, 172, text=day[5:], font=font, fill=colors.muted)
        if len(points) >= 4:
            canvas.create_line(*points, fill=colors.blue, width=2)

    canvas.bind("<Configure>", draw)
    return canvas
