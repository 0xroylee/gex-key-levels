"""Compact positioning strip and theme-aware chart for the selected symbol."""
from queue import Empty
from time import monotonic
import tkinter as tk

from .charts import trend_chart
from .crowding import CrowdingFeed, source_keys


def display(value, format_spec):
    return format(value, format_spec) if value is not None else "N/A"


class CrowdingPanel:
    def __init__(self, viewer):
        self.viewer = viewer
        self.feed = CrowdingFeed()
        self.entries = {}
        self.prune()
        self.target = None
        self.next_request = 0
        self.popup = None
        self.body = None
        self.include_in_copy = tk.BooleanVar(master=viewer.window, value=False)

    def build(self, parent):
        v = self.viewer
        bar = tk.Frame(parent, bg=v.colors.raised, highlightbackground=v.colors.rule, highlightthickness=1)
        bar.grid(row=8, column=0, sticky="ew", padx=12, pady=(0, 7))
        bar.grid_columnconfigure((1, 2, 3, 4), weight=1, uniform="crowding")
        self.button = v.button(bar, v.t("crowd.title"), self.open)
        self.button.grid(row=0, column=0, rowspan=2, padx=4, pady=3, sticky="w")
        self.values = []
        wrapped = []
        for column, key in enumerate(("crowd.short_avg", "crowd.float_dtc", "crowd.pc_oi", "crowd.cot_rank"), 1):
            label = v.label(bar, v.t(key), 8, bg=v.colors.raised, fg=v.colors.muted, justify="left")
            label.grid(row=0, column=column, sticky="ew", padx=(3, 2), pady=(3, 0))
            value = v.label(bar, "N/A", 9, bg=v.colors.raised, bold=True)
            value.grid(row=1, column=column, sticky="ew", padx=(3, 2), pady=(0, 3))
            self.values.append(value)
            wrapped.extend((label, value))

        def wrap(event):
            width = max(55, (event.width - self.button.winfo_reqwidth() - 32) // 4)
            for widget in wrapped:
                widget.configure(wraplength=width)

        bar.bind("<Configure>", wrap)

    def prune(self):
        v = self.viewer
        active = {pair for symbol in v.config["watchlist"] for pair in source_keys(symbol).items()}
        if v.provider == "demo" or not v.config["yahoo"]["allow_network"]:
            active.clear()
        self.entries = {pair: data for pair, data in self.entries.items() if pair in active}
        self.active = active
        self.feed.retain(active)

    def get(self, source):
        key = source_keys(self.viewer.selected).get(source)
        result = self.entries.get((source, key)) if self.viewer.provider != "demo" else None
        return result.data if result and result.data else {}

    def option_metrics(self):
        card = self.viewer.cards.get(self.viewer.selected, {})
        near = (card.get("front") or {}).get("put_call") or {}
        full = (card.get("all") or {}).get("put_call") or {}
        return near, full

    def full_metric(self, full, key):
        if full:
            return display(full.get(key), ".2f")
        if self.viewer.selected not in self.viewer.comparing:
            return self.viewer.t("crowd.unloaded")
        return self.viewer.t("status.unavailable" if self.viewer.selected in self.viewer.errors else "crowd.pending_all")

    def tick(self):
        v = self.viewer
        target = v.selected if v.provider == "yahoo" and v.config["yahoo"]["allow_network"] else None
        now = monotonic()
        if target != self.target or now >= self.next_request:
            self.feed.request(target)
            self.target, self.next_request = target, now + 60
        changed = False
        while True:
            try:
                source, key, value = self.feed.messages.get_nowait()
            except Empty:
                break
            if (source, key) not in self.active:
                continue
            same = self.entries.get((source, key)) == value
            self.entries[source, key] = value
            changed |= not same and source_keys(v.selected).get(source) == key
        if changed:
            self.refresh()

    def refresh(self):
        v = self.viewer
        volume, yahoo, cot = (self.get(key) for key in ("volume", "yahoo", "cot"))
        keys = source_keys(v.selected)
        equity = keys.get("volume")
        title = v.t("crowd.title")
        self.button.configure(text=f"{title} · {equity}" if equity and equity != v.selected else title)
        near, full = self.option_metrics()
        ranks = cot.get("leveraged", {})
        ratios = f"{display(near.get('oi'), '.2f')} / {self.full_metric(full, 'oi')}"
        pct = display(yahoo.get("float_pct"), ".2f")
        float_days = f"{pct + '%' if pct != 'N/A' else pct} / {display(yahoo.get('days'), '.2f')}"
        avg = self.as_pct(volume.get("average"))
        cot_rank = self.as_pct(ranks.get("percentile"))
        if v.selected and "cot" not in keys:
            cot_rank = v.t("crowd.cot_not_applicable")
        for widget, text in zip(self.values, (avg, float_days, ratios, cot_rank)):
            widget.configure(text=text)
        if self.popup and self.popup.winfo_exists():
            self.draw_detail(v, near, full)

    def open(self):
        if self.popup and self.popup.winfo_exists():
            self.popup.lift()
            return
        v = self.viewer
        self.popup = tk.Toplevel(v.window, bg=v.colors.panel)
        self.popup.transient(v.window)
        self.body = tk.Frame(self.popup, bg=v.colors.panel)
        self.body.pack(fill="both", expand=True, padx=14, pady=11)
        self.refresh()

    def date_label(self, source, payload):
        key = source_keys(self.viewer.selected).get(source)
        reading = self.entries.get((source, key))
        return f"{payload.get('date') or 'N/A'}{self.viewer.t('crowd.cached') if reading and reading.stale else ''}"

    def draw_detail(self, v, near, full):
        if self.popup is None or self.body is None:
            return

        t, colors = v.t, v.colors
        self.popup.title(t("crowd.title"))
        self.popup.configure(bg=colors.panel)
        self.body.configure(bg=colors.panel)
        for child in self.body.winfo_children():
            child.destroy()
        keys = source_keys(v.selected)
        if keys.get("volume") and keys["volume"] != v.selected:
            self.line(t("crowd.proxy", etf=keys["volume"]), bold=True)
        volume, interest, yahoo, cot = (self.get(key) for key in ("volume", "interest", "yahoo", "cot"))
        self.line(t("crowd.short_volume", date=self.date_label("volume", volume),
                    latest=self.as_pct((volume.get("history") or [[None, None]])[-1][1]),
                    average=self.as_pct(volume.get("average")), rank=self.as_pct(volume.get("percentile"))))
        history = volume.get("history")
        if history:
            trend_chart(self.body, history, colors, v.font).pack(fill="x", pady=(4, 6))
        self.line(t("crowd.interest", value=display(interest.get("shares"), ",.0f"),
                    date=self.date_label("interest", interest)))
        self.line(t("crowd.yahoo_detail", value=self.as_pct(yahoo.get("float_pct"), ".2f"),
                    days=display(yahoo.get("days"), ".2f"), date=self.date_label("yahoo", yahoo)))
        self.line(t("crowd.option_detail", near=display(near.get("oi"), ".2f"), full=self.full_metric(full, "oi"),
                    near_vol=display(near.get("volume"), ".2f"), full_vol=self.full_metric(full, "volume")))
        future = keys.get("cot")
        if future:
            self.line(t("crowd.cot", future=future, date=self.date_label("cot", cot)), bold=True)
            for group in ("leveraged", "manager"):
                data = cot.get(group, {})
                rank = data.get("short_percentile")
                state = "crowd.sparse" if rank is not None and rank < 15 else (
                    "crowd.crowded" if rank is not None and rank > 85 else "crowd.neutral")
                state_text = t(state) if rank is not None else "N/A"
                self.line(t("crowd.cot_row", group=t(f"crowd.{group}"), net=display(data.get("net"), "+,.0f"),
                            percentile=self.as_pct(data.get("percentile")),
                            short=self.as_pct(rank), state=state_text),
                          tone=(colors.down_text if state == "crowd.crowded" else
                                colors.up_text if state == "crowd.sparse" else colors.muted))
        elif v.selected:
            self.line(t("crowd.cot_na"), tone=colors.muted)
        self.line(t("crowd.note"), tone=colors.hint)
        tk.Checkbutton(self.body, text=t("crowd.include"), variable=self.include_in_copy, font=(v.font, 9),
                       bg=colors.panel, fg=colors.text, selectcolor=colors.card, activebackground=colors.panel,
                       activeforeground=colors.text, anchor="w").pack(fill="x", pady=(3, 0))

    def line(self, text, bold=False, tone=None):
        self.viewer.label(self.body, text, size=9, fg=tone, bold=bold, wraplength=590,
                          justify="left").pack(fill="x", pady=2)

    @staticmethod
    def as_pct(value, spec=".1f"):
        return f"{format(value, spec)}%" if value is not None else "N/A"

    def copy_reference(self):
        if not self.include_in_copy.get():
            return None
        return {
            "volume": self.get("volume"), "cot": self.get("cot"),
            "equity": source_keys(self.viewer.selected).get("volume"),
            "future": source_keys(self.viewer.selected).get("cot"),
        }
