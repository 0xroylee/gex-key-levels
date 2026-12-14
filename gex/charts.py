"""Native charts in logical Tk pixels. Only the Tk thread owns canvas items."""
from __future__ import annotations

import math
import tkinter as tk
from tkinter import font as tkfont

from .presentation import BoardCard, ChartGeometry, chart_geometry, display_level, level_geometry, level_text
from .theme import Palette
from .probability import Profile, combined


def probability_text(value):
    if value >= .9995:
        return ">99.9%"
    if value < .0005:
        return "<0.1%"
    return f"{value:.1%}"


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
        self.profile: Profile | None = None
        self.expanded = False
        self.targets = []
        self.divider = 0.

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

    def show(self, card: BoardCard | None, scopes: tuple[str, ...], empty: str, distribution=None):
        self.profile = distribution
        self.empty = empty
        self.data = []
        if self.profile:
            obs = self.profile.record.obs
            self.data = [level_geometry(combined(obs), obs.spot, .08, self.profile.limits)]
        else:
            for key in scopes:
                panel = card.get(key) if card else None
                self.data.append(chart_geometry(card, panel) if card and panel and panel["levels"] else None)
        self.redraw()

    def redraw(self):
        width, height = self.winfo_width(), self.winfo_height()
        if width < 100 or height < 60 or not self.data:
            return
        self.counts.clear()
        self.targets.clear()
        span = width / len(self.data)
        if self.profile:
            span = self.divider = int(width * (.43 if self.expanded else .49))
        for i, plot in enumerate(self.data):
            if plot is None:
                self.item("empty", self.create_text, ((i + .5) * span, height / 2),
                          text=self.empty, fill=self.colors.muted, font=self.label, width=span - 20)
            else:
                self.draw_panel(plot, i * span, span, height)
        if self.profile:
            self.draw_probability(self.profile, span, width, height)
        for layer, index in list(self.items):
            if index >= self.counts.get(layer, 0):
                self.delete(self.items.pop((layer, index)))
        for layer in ("bars", "marker", "spot", "reference", "leader", "background", "label"):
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
            if width < 360:
                continue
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


    def draw_probability(self, data: Profile, left, width, height):
        c = self.colors
        top, bottom = 12, height - self.axis.metrics("linespace") - 10
        low, high = data.limits
        spot = data.record.obs.spot
        self.item("grid", self.create_line, (left, 4, left, height-4), fill=c.rule)
        if not data.rows:
            self.item("empty", self.create_text, ((width+left)/2, height/2),
                      text="N/A", fill=c.muted, font=self.label, width=width-left-20)
            return
        def y(price):
            return top + (high - price) / (high - low) * (bottom - top)

        def caption(row):
            if data.mode == "touch":
                return f"{row.price:,.2f}"
            return f"{row.low:,.2f}–{row.high:,.2f}"

        labels = [caption(r) for r in data.rows]
        gutter = max(map(self.axis.measure, labels)) + 16
        start = left + min(gutter, (width - left) * .50)
        right = width - 47
        largest = max(max(r.iv, r.value) for r in data.rows)
        scale = max(1, right-start) / max(largest, .001)
        row_height = (bottom-top)/len(data.rows)
        h = min(15., max(1., row_height * .68))
        previous = height + 100
        for i, (row, label) in enumerate(zip(data.rows, labels)):
            cy = bottom - (i + .5)*row_height if data.mode == "range" else y(row.price)
            self.targets.append((cy, row))
            selected = row.low <= spot < row.high if data.mode == "close" else (
                (row.low, row.high) == data.bounds if data.mode == "range" else False)
            color = c.blue if selected else c.muted
            if row.gex is not None and self.expanded:
                self.item("prob", self.create_rectangle, (start, cy-h/2, start + row.iv*scale, cy),
                          outline="", fill=c.gold)
                self.item("prob", self.create_rectangle, (start, cy+.5, start + row.value*scale, cy+h/2),
                          outline="", fill=c.blue)
            else:
                self.item("prob", self.create_rectangle, (start, cy-h/2, start + row.value*scale, cy+h/2),
                          outline="", fill=c.blue if selected or row.gex is not None else c.muted)
                if row.gex is not None:
                    x = start + row.iv*scale
                    self.item("marker", self.create_line, (x, cy-h/2-1, x, cy+h/2+1), fill=c.gold, width=2)
            if previous - cy >= self.axis.metrics("linespace"):
                self.item("axis", self.create_text, (start-7, cy), text=label, anchor="e", font=self.axis, fill=color)
                self.item("axis", self.create_text, (width-4, cy), text=probability_text(row.value),
                          anchor="e", font=self.axis, fill=c.text)
                previous = cy
        self.tag_raise("marker")
        if data.mode != "range":
            self.item("spot", self.create_line, (left+1, y(spot), width-1, y(spot)), dash=(3, 4), fill=c.blue)
        self.item("axis", self.create_text, (start, bottom+5), anchor="n", text="0%", font=self.axis, fill=c.muted)
        self.item("axis", self.create_text, (right, bottom+5), anchor="n", text=f"{largest:.1%}",
                  font=self.axis, fill=c.muted)

    def hit(self, event):
        if not self.profile or not self.targets:
            return None
        if event.x >= self.divider:
            return min(self.targets, key=lambda pair: abs(pair[0]-event.y))[1]
        low, high = self.profile.limits
        fraction = (event.y-12) / max(1, self.winfo_height()-self.axis.metrics("linespace")-22)
        return high - max(0, min(1, fraction)) * (high-low)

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
