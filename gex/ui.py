from __future__ import annotations

from datetime import datetime
from queue import Empty
from tkinter import TclError, filedialog, font as tkfont, ttk
from weakref import proxy
from zoneinfo import ZoneInfo
import ctypes
import logging
import math
import os
import tkinter as tk

from . import __version__, presentation as board
from .charts import LevelChart
from .config import normalize_symbol
from .crowding_view import CrowdingPanel
from .diagnostics_view import DiagnosticsPanel
from .export import save_board
from .forecast_view import ForecastPanel
from .i18n import LOCALES, Translator, error_message, message
from .model import NY
from .providers import PROVIDER_LABELS
from .sentiment import INDICATORS, SentimentFeed
from .update_view import UpdatePanel
from .worker import QuoteWorker, RefreshPlan
from .theme import palette

FONTS = {"zh-CN": "Microsoft YaHei UI", "zh-TW": "Microsoft JhengHei UI",
         "en": "Segoe UI", "es": "Segoe UI", "ja": "Yu Gothic UI", "ko": "Malgun Gothic"}
TEMPLATES = {"overview": "copy.overview", "long": "copy.long"}
MARKET_COLORS = ("#ed6975", "#f29b69", "#e2c36f", "#a1cc7f", "#65c997")
TIPS = ("hint.flip", "hint.positive", "hint.negative")


def screen_font(window, language):
    if window.tk.call("tk", "windowingsystem") == "aqua":
        return tkfont.nametofont("TkDefaultFont", root=window).actual("family")
    preferred = FONTS[language]
    return preferred if preferred in tkfont.families(window) else "TkDefaultFont"


def enable_dpi_awareness():
    if os.name == "nt":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except OSError:
            pass


def delta_text(value):
    return f"{value:+.1f}" if abs(value) >= .05 else "0.0"


def tooltip(widget, message, font, colors):
    handle = {"job": None, "popup": None}

    def show():
        handle["job"] = None
        if not widget.winfo_exists():
            return
        popup = handle["popup"] = tk.Toplevel(widget)
        popup.overrideredirect(True)
        popup.attributes("-topmost", True)
        body = tk.Label(popup, text=message, bg=colors.raised, fg=colors.text, padx=10, pady=7,
                        font=(font, 10), justify="left", wraplength=300)
        body.pack()
        popup.update_idletasks()
        left = min(widget.winfo_rootx(), widget.winfo_screenwidth() - popup.winfo_reqwidth() - 10)
        popup.geometry(f"+{max(0, left)}+{widget.winfo_rooty() + widget.winfo_height() + 5}")

    def enter(_event):
        handle["job"] = widget.after(350, show)

    def leave(_event):
        if handle["job"]:
            widget.after_cancel(handle["job"])
            handle["job"] = None
        if handle["popup"]:
            handle["popup"].destroy()
            handle["popup"] = None

    widget.bind("<Enter>", enter)
    widget.bind("<Leave>", leave)
    widget.bind("<Destroy>", leave)


class Viewer:
    def __init__(self, window, settings, provider=None, disable_cnn=False):
        self.window = window
        self.settings = settings
        self.config = settings.values
        self.zone = ZoneInfo(self.config["display_timezone"])
        self.colors = palette(self.config.get("theme"))
        self.t = Translator(settings.language)
        self.font = screen_font(window, self.t.language)
        self.provider = provider or self.config["provider"]
        self.selected = self.config["selected_symbol"]
        self.cards: dict[str, board.BoardCard] = {}
        self.errors = {}
        self.tiles = {}
        self.comparing: set[str] = set()
        self.next_expiry: datetime | None = None
        self.tab = "front"
        self.details = False
        self.resize_job = self.copy_job = self.tick_job = None
        self.plan = RefreshPlan()
        self.tick_fast = False
        self.last_status = ("status.loading", self.colors.gold)
        self.status = tk.StringVar(value=self.t("status.loading"))
        self.chosen_provider = tk.StringVar(value=self.t(PROVIDER_LABELS[self.provider]))
        self.chosen_template = tk.StringVar(value=self.t(TEMPLATES[self.config["copy_template"]]))
        self.chosen_language = tk.StringVar(value=LOCALES[self.t.language])
        self.auto_text = tk.StringVar(value=self.t("ui.pause" if self.config["auto_refresh"] else "ui.resume"))
        self.add_value = tk.StringVar()
        self.sentiment_value = None
        self.sentiment_state = "cnn.loading"
        self.sentiment_popup = None
        self.sentiment_body = None
        # Keep Tk variables out of cycles that a background worker could finalize.
        owner = proxy(self)
        self.crowding = CrowdingPanel(owner)
        self.updates = UpdatePanel(owner)
        self.diagnostics = DiagnosticsPanel(owner)
        options = self.config["sentiment"]
        self.sentiment_feed = SentimentFeed(options, settings.data_dir / "cnn-cache.json") if options["enabled"] and not disable_cnn else None
        if not self.sentiment_feed:
            self.sentiment_state = "cnn.disabled"
        self.worker = QuoteWorker()
        self.forecast = ForecastPanel(owner)
        self.forecast.sync()

        window.title(f"{self.t('app.title')} v{__version__}")
        window.configure(bg=self.colors.ground)
        width = min(1480, window.winfo_screenwidth() - 44)
        height = min(880, window.winfo_screenheight() - 76)
        window.geometry(f"{width}x{height}")
        window.minsize(900, min(740, max(570, window.winfo_screenheight() - 76)))
        window.protocol("WM_DELETE_WINDOW", self.close)
        self.build()
        self.bind_keys()
        self.rebuild_tiles()
        self.paint_panel()
        self.paint_sentiment()
        self.request()
        if self.sentiment_feed:
            self.sentiment_feed.thread.start()
        self.tick()
        if self.provider != "demo":
            window.after_idle(self.updates.start_check)
        self.auto_job = window.after(int(self.config["refresh_seconds"] * 1000), self.auto_poll)

    def label(self, parent, text="", size=10, fg=None, bg=None, bold=False, **options):
        return tk.Label(parent, text=text, bg=bg or self.colors.panel, fg=fg or self.colors.text, anchor="w",
                        font=(self.font, size, "bold" if bold else "normal"), **options)

    def button(self, parent, text, action, primary=False, **options):
        role = "Primary.TButton" if primary else "Board.TButton"
        return ttk.Button(parent, text=text, command=action, style=role, cursor="hand2", **options)

    def configure_style(self):
        c = self.colors
        style = ttk.Style(self.window)
        style.theme_use("clam")
        style.configure("Board.Vertical.TScrollbar", background=c.raised, troughcolor=c.panel,
                        bordercolor=c.panel, arrowcolor=c.muted, width=8, arrowsize=6)
        for name, bg, fg, border in (
                ("Board.TButton", c.panel, c.text, c.rule),
                ("Primary.TButton", c.primary, c.primary_text, c.primary),
                ("Chart.TButton", c.ground, c.text, c.ground),
                ("Active.TButton", c.selected, c.blue, c.blue),
                ("Remove.TButton", c.card, c.muted, c.card),
                ("Board.TMenubutton", c.panel, c.text, c.rule)):
            small = name == "Remove.TButton"
            style.configure(name, width=0, arrowcolor=fg, background=bg, foreground=fg, bordercolor=border, lightcolor=bg,
                            darkcolor=bg, focuscolor=c.blue, relief="flat", anchor="center",
                            padding=(3, 0) if small else (9, 5), font=(self.font, 11, "bold" if name in
                            ("Primary.TButton", "Active.TButton") else "normal"))
            style.map(name, background=[("disabled", c.raised), ("pressed", c.selected), ("active", c.hover)],
                      foreground=[("disabled", c.muted), ("pressed", c.text), ("active", c.text)],
                      bordercolor=[("focus", c.blue), ("active", c.border)], relief=[("pressed", "flat")])

    def bind_keys(self):
        modifier = "Command" if self.window.tk.call("tk", "windowingsystem") == "aqua" else "Control"

        def shortcut(event, action):
            if event.keysym == "c" and isinstance(event.widget, tk.Entry):
                return
            action()
            return "break"

        for key, action in (("r", self.refresh), ("k", lambda: self.entry.focus_set()),
                            ("c", self.copy_report), ("e", lambda: self.export_button.invoke())):
            self.window.bind(f"<{modifier}-{key}>", lambda event, fn=action: shortcut(event, fn))
        for key, delta in (("Up", -1), ("Down", 1)):
            self.window.bind(f"<{key}>", lambda event, step=delta: self.move_selection(event, step))

    def move_selection(self, event, delta):
        if isinstance(event.widget, tk.Entry) or not self.tiles:
            return
        symbols = self.config["watchlist"]
        index = max(0, min(len(symbols) - 1, symbols.index(self.selected) + delta))
        ticker = symbols[index]
        if ticker != self.selected:
            self.select(ticker)
        self.tiles[ticker][0].focus_set()
        self.reveal_watch_tile(self.tiles[ticker][0])
        return "break"

    def build(self):
        c = self.colors
        self.configure_style()
        self.content = tk.Frame(self.window, bg=c.ground)
        self.content.pack(fill="both", expand=True)
        top = tk.Frame(self.content, bg=c.ground)
        top.pack(fill="x", padx=17, pady=(10, 9))
        self.label(top, "GEX", 17, bg=c.ground, bold=True).pack(side="left", padx=(0, 14))
        more = ttk.Menubutton(top, text="•••", width=3, style="Board.TMenubutton", cursor="hand2", takefocus=True)
        more.pack(side="right")
        menu = self.more_menu = tk.Menu(more, tearoff=False)
        more.configure(menu=menu)
        for title, values, variable, action in (
                ("ui.language", LOCALES.values(), self.chosen_language, self.change_language),
                ("ui.template", [self.t(k) for k in TEMPLATES.values()], self.chosen_template, self.change_template),
                ("ui.provider", [self.t(k) for k in PROVIDER_LABELS.values()], self.chosen_provider, self.change_source)):
            submenu = tk.Menu(menu, tearoff=False)
            for text in values:
                submenu.add_radiobutton(label=text, value=text, variable=variable, command=action)
            menu.add_cascade(label=self.t(title), menu=submenu)
        menu.add_command(label=self.t("p.tracking"), command=self.forecast.edit_tracking)
        menu.add_command(label=self.t("theme." + c.other().name), command=self.toggle_theme)
        menu.add_command(label=self.auto_text.get(), command=self.toggle)
        auto_index = menu.index("end")
        assert auto_index is not None
        self.auto_index = auto_index
        menu.add_separator()
        menu.add_command(label=self.t("diag.title"), command=self.diagnostics.open)
        diagnostic_index = menu.index("end")
        assert diagnostic_index is not None
        self.diagnostic_index = diagnostic_index
        menu.add_command(label=self.t("update.check"), command=self.updates.click)
        self.export_button = self.button(top, self.t("ui.export"), self.export_board)
        self.copy_button = self.button(top, self.t("ui.copy"), self.copy_report)
        self.refresh_button = self.button(top, self.t("ui.refresh"), self.refresh, True)
        for button in (self.export_button, self.copy_button, self.refresh_button):
            button.pack(side="right", padx=(0, 6))
        self.updates.build(top)
        self.lamp = tk.Canvas(top, width=11, height=13, bg=c.ground, highlightthickness=0)
        self.lamp.pack(side="left", padx=(0, 5))
        self.lamp_dot = self.lamp.create_oval(2, 3, 9, 10, fill=c.gold, outline="")
        self.label(top, size=11, fg=c.muted, bg=c.ground, textvariable=self.chosen_provider).pack(side="left")
        self.status_view = self.label(top, size=11, fg=c.muted, bg=c.ground, textvariable=self.status)
        self.status_view.pack(side="left", padx=9, fill="x", expand=True)
        layout = tk.Frame(self.content, bg=self.colors.ground)
        layout.pack(fill="both", expand=True, padx=17, pady=(0, 12))
        layout.grid_columnconfigure(1, weight=1)
        layout.grid_rowconfigure(0, weight=1)
        sidebar = tk.Frame(layout, bg=self.colors.panel, width=269)
        sidebar.grid(row=0, column=0, sticky="ns", padx=(0, 10))
        sidebar.pack_propagate(False)
        self.label(sidebar, self.t("ui.watchlist"), 12, bold=True).pack(fill="x", padx=13, pady=(11, 7))
        add = tk.Frame(sidebar, bg=self.colors.panel)
        add.pack(fill="x", padx=10, pady=(0, 7))
        self.entry = entry = tk.Entry(add, textvariable=self.add_value, bg=self.colors.ground, fg=self.colors.text, insertbackground=self.colors.text,
                         relief="flat", highlightbackground=self.colors.rule, highlightcolor=self.colors.blue, highlightthickness=1,
                         font=(self.font, 10), width=8)
        entry.pack(side="left", fill="x", expand=True, ipady=4)
        entry.bind("<Return>", lambda _event: self.add_symbol())
        tooltip(entry, self.t("ui.symbol_hint"), self.font, self.colors)
        self.button(add, self.t("ui.add"), self.add_symbol).pack(side="right", padx=(5, 0))

        self.build_sentiment(sidebar)
        viewport = tk.Frame(sidebar, bg=self.colors.panel)
        viewport.pack(fill="both", expand=True, pady=(0, 4))
        self.watch_canvas = tk.Canvas(viewport, bg=self.colors.panel, borderwidth=0, highlightthickness=0,
                                      yscrollincrement=12)
        self.watch_canvas.pack(side="left", fill="both", expand=True)
        self.watch_scrollbar = ttk.Scrollbar(viewport, orient="vertical", style="Board.Vertical.TScrollbar",
                                             command=self.watch_canvas.yview)
        self.watch_canvas.configure(yscrollcommand=self.update_watch_scrollbar)
        self.watch_frame = tk.Frame(self.watch_canvas, bg=self.colors.panel)
        content = self.watch_canvas.create_window((0, 0), window=self.watch_frame, anchor="nw")
        self.watch_frame.bind("<Configure>", self.update_watch_region)
        self.watch_canvas.bind("<Configure>",
                               lambda event: self.watch_canvas.itemconfigure(content, width=event.width))
        self.watch_wheel_delta = 0
        for view in (self.watch_canvas, self.watch_frame, self.watch_scrollbar):
            view.bind("<MouseWheel>", self.scroll_watch)

        detail = tk.Frame(layout, bg=self.colors.panel)
        detail.grid(row=0, column=1, sticky="nsew")
        detail.grid_columnconfigure(0, weight=1)
        detail.grid_rowconfigure(6, weight=1)
        heading = tk.Frame(detail, bg=self.colors.panel)
        heading.grid(row=0, column=0, sticky="ew", padx=12, pady=(9, 7))
        self.title = self.label(heading, size=21, bold=True)
        self.title.pack(side="left")
        self.quote_meta = self.label(heading, size=9, fg=self.colors.muted)
        self.quote_meta.pack(side="right", padx=(8, 0), fill="x", expand=True)
        self.quote_meta.configure(anchor="e", justify="right")

        self.auth_bar = tk.Frame(detail, bg=self.colors.raised)
        self.auth_bar.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 7))
        self.label(self.auth_bar, self.t("ui.authorization"), size=9,
                   bg=self.colors.raised, fg=self.colors.muted).pack(side="left", padx=9, pady=5)
        self.button(self.auth_bar, self.t("ui.enable_yahoo"), self.enable_yahoo).pack(side="right", padx=4, pady=2)

        keys = tk.Frame(detail, bg=self.colors.panel)
        keys.grid(row=2, column=0, sticky="ew", padx=12)
        self.key_tiles = []
        captions = []
        for col, (title, tone) in enumerate(((self.t("level.flip"), self.colors.gold),
                                             (self.t("level.positive"), self.colors.up_text),
                                             (self.t("level.negative"), self.colors.down_text))):
            keys.grid_columnconfigure(col, weight=1, uniform="key")
            frame = tk.Frame(keys, bg=self.colors.card, highlightthickness=1, highlightbackground=self.colors.rule)
            frame.grid(row=0, column=col, sticky="nsew", padx=(0, 7) if col < 2 else 0)
            caption = tk.Frame(frame, bg=self.colors.card)
            caption.pack(fill="x", padx=9, pady=(6, 2))
            caption_text = self.label(caption, title, 10, fg=tone, bg=self.colors.card, bold=True, justify="left")
            hint = self.label(caption, "?", 9, fg=self.colors.muted, bg=self.colors.raised, cursor="question_arrow", padx=5)
            hint.pack(side="right", padx=(4, 0))
            caption_text.pack(side="left", fill="x", expand=True)
            captions.append(caption_text)
            tooltip(hint, self.t(TIPS[col]), self.font, self.colors)
            top_value = self.label(frame, "—", 15, bg=self.colors.card, bold=True)
            sub_value = self.label(frame, bg=self.colors.card, fg=self.colors.muted, size=9, justify="left")
            top_value.pack(fill="x", padx=9)
            sub_value.pack(fill="x", padx=9, pady=(1, 6))
            self.key_tiles.append((top_value, sub_value))

        def fit_tiles(event):
            # Use the whole row so rounding between equal-width columns cannot loop.
            width = event.width // 3
            for caption, (_, sub) in zip(captions, self.key_tiles):
                caption.configure(wraplength=max(90, width - 56))
                sub.configure(wraplength=max(115, width - 27))

        keys.bind("<Configure>", fit_tiles)

        self.summary = self.label(detail, size=11, justify="left", wraplength=650)
        self.summary.grid(row=3, column=0, sticky="ew", padx=12, pady=(7, 4))
        self.far = self.label(detail, size=9, fg=self.colors.muted, justify="left", wraplength=650)
        self.far.grid(row=4, column=0, sticky="ew", padx=12, pady=(0, 5))

        controls = tk.Frame(detail, bg=c.panel)
        controls.grid(row=5, column=0, sticky="ew", padx=12)
        self.forecast.build(controls)
        header = tk.Frame(controls, bg=c.ground)
        header.pack(fill="x")
        header.grid_columnconfigure((0, 1), weight=1, uniform="chart")
        self.chart_front = self.button(header, "", lambda: self.show_tab("front"))
        self.chart_full = self.button(header, "", lambda: self.show_tab("all"))
        self.chart_front.grid(row=0, column=0, sticky="ew")
        self.compare_button = self.button(header, "", self.toggle_comparison)
        self.compare_button.grid(row=0, column=2)
        self.info_button = self.button(header, "ⓘ", self.toggle_details)
        self.info_button.configure(width=2)
        self.info_button.grid(row=0, column=3, padx=(4, 0))
        tooltip(self.info_button, self.t("chart.legend"), self.font, c)
        self.chart = LevelChart(detail, c, self.font)
        self.chart.grid(row=6, column=0, sticky="nsew", padx=12)
        self.chart.bind("<Configure>", self.resize)
        self.forecast.bind(self.chart)
        detail.bind("<Configure>", lambda event: self.wrap_notes(event.width))
        self.tech = self.label(detail, size=8, fg=self.colors.muted, justify="left", wraplength=650)
        self.tech.grid(row=7, column=0, sticky="ew", padx=12, pady=(6, 8))
        if not self.details:
            self.tech.grid_remove()
        self.crowding.build(detail)

    def build_sentiment(self, parent):
        card = tk.Frame(parent, bg=self.colors.ground, cursor="hand2", highlightthickness=1,
                        highlightbackground=self.colors.border)
        card.pack(side="bottom", fill="x", padx=9, pady=(4, 9))
        title = self.label(card, self.t("cnn.card_title"), 9, fg=self.colors.muted, bg=self.colors.ground, bold=True,
                           justify="left", wraplength=212, cursor="hand2")
        title.pack(fill="x", padx=8, pady=(5, 1))
        self.sentiment_text = self.label(card, self.t("cnn.loading"), 10, bg=self.colors.ground, bold=True,
                                         justify="left", wraplength=212, cursor="hand2")
        self.sentiment_text.pack(fill="x", padx=8)
        self.sentiment_cache_badge = self.label(card, self.t("cnn.cached"), 8, fg=self.colors.muted, bg=self.colors.ground,
                                                cursor="hand2")
        self.sentiment_bar = tk.Canvas(card, width=188, height=11, bg=self.colors.ground, highlightthickness=0, cursor="hand2")
        self.sentiment_bar.pack(fill="x", padx=8, pady=(2, 4))
        self.sentiment_bar.bind("<Configure>", lambda _event: self.paint_sentiment())
        for widget in (card, title, self.sentiment_text, self.sentiment_cache_badge, self.sentiment_bar):
            widget.bind("<Button-1>", lambda _event: self.open_sentiment())

    def rebuild_tiles(self):
        for widget in self.watch_frame.winfo_children():
            widget.destroy()
        self.tiles.clear()
        self.crowding.prune()
        for ticker in self.config["watchlist"]:
            tile = tk.Frame(self.watch_frame, bg=self.colors.ground, cursor="hand2", takefocus=True,
                            highlightthickness=1, highlightcolor=self.colors.blue, highlightbackground=self.colors.panel)
            tile.pack(fill="x", padx=7, pady=(0, 3))
            tile.grid_columnconfigure(1, weight=1)
            name = self.label(tile, ticker, 11, bold=True, bg=self.colors.ground)
            price = self.label(tile, "—", 11, bold=True, bg=self.colors.ground)
            metrics = tk.Frame(tile, bg=self.colors.ground)
            metrics.grid(row=1, column=0, columnspan=3, sticky="ew")
            metrics.grid_columnconfigure(0, weight=1)
            flip = self.label(metrics, "Flip  —", 9, fg=self.colors.muted, bg=self.colors.ground)
            change_label = self.label(metrics, size=9, fg=self.colors.muted, bg=self.colors.ground, padx=4)
            badge = self.label(tile, self.t("status.wait_quote"), 9, fg=self.colors.muted, bg=self.colors.raised, padx=5,
                               justify="left", wraplength=202)
            name.grid(row=0, column=0, sticky="w", padx=8, pady=(3, 0))
            price.configure(padx=4)
            price.grid(row=0, column=1, sticky="e", padx=(4, 9), pady=(5, 0))
            flip.grid(row=0, column=0, sticky="w", padx=(8, 4))
            change_label.grid(row=0, column=1, sticky="e", padx=(4, 9))
            badge.grid(row=2, column=0, columnspan=3, sticky="w", padx=8, pady=(0, 3))
            if len(self.config["watchlist"]) > 1:
                remove = ttk.Button(tile, text="×", command=lambda symbol=ticker: self.remove_symbol(symbol),
                                    style="Remove.TButton", width=2, cursor="hand2")
                remove.grid(row=0, column=2, sticky="ne", padx=(0, 5), pady=(4, 0))
                tooltip(remove, self.t("ui.remove", ticker=ticker), self.font, self.colors)
                remove.bind("<MouseWheel>", self.scroll_watch)
            for widget in (tile, metrics, name, price, flip, change_label, badge):
                widget.bind("<Button-1>", lambda _event, symbol=ticker: self.select(symbol))
                widget.bind("<Button-3>", lambda event, symbol=ticker: self.ask_remove(event, symbol))
                widget.bind("<MouseWheel>", self.scroll_watch)
            tile.bind("<Return>", lambda _event, symbol=ticker: self.select(symbol))
            tile.bind("<FocusIn>", lambda event: self.reveal_watch_tile(event.widget))
            self.tiles[ticker] = (tile, name, price, flip, change_label, badge)
        self.paint_tiles()

    def wrap_notes(self, width):
        self.quote_meta.configure(wraplength=max(200, width - self.title.winfo_reqwidth() - 48))
        for widget in (self.summary, self.far, self.tech):
            widget.configure(wraplength=max(400, width - 30))

    def update_watch_region(self, _event):
        self.watch_canvas.configure(scrollregion=self.watch_canvas.bbox("all"))

    def update_watch_scrollbar(self, first, last):
        self.watch_scrollbar.set(first, last)
        fits = float(first) <= 0 and float(last) >= 1
        if fits and self.watch_scrollbar.winfo_manager():
            self.watch_scrollbar.pack_forget()
        elif not fits and not self.watch_scrollbar.winfo_manager():
            self.watch_scrollbar.pack(side="right", fill="y", before=self.watch_canvas)

    def scroll_watch(self, event):
        first, last = self.watch_canvas.yview()
        if first <= 0 and last >= 1:
            return
        if self.window.tk.call("tk", "windowingsystem") == "aqua":
            self.watch_canvas.yview_scroll(-event.delta, "units")
            return "break"
        self.watch_wheel_delta += event.delta
        steps = int(self.watch_wheel_delta / 120)
        if steps:
            self.watch_wheel_delta -= steps * 120
            self.watch_canvas.yview_scroll(-steps * 3, "units")
        return "break"

    def reveal_watch_tile(self, tile):
        top = self.watch_canvas.canvasy(0)
        height = self.watch_canvas.winfo_height()
        tile_top = tile.winfo_y()
        tile_bottom = tile_top + tile.winfo_height()
        if tile_top < top:
            self.watch_canvas.yview_moveto(tile_top / self.watch_frame.winfo_height())
        elif tile_bottom > top + height:
            self.watch_canvas.yview_moveto((tile_bottom - height) / self.watch_frame.winfo_height())

    def persist(self):
        try:
            self.settings.save()
        except OSError:
            self.set_status("status.config_failed", self.colors.down_text)

    def select(self, ticker, refresh_all=False):
        previous = self.selected
        self.selected = ticker
        self.tab = "all" if ticker in self.comparing else "front"
        self.config["selected_symbol"] = ticker
        self.forecast.sync()
        self.persist()
        self.paint_tiles({previous, ticker})
        self.paint_panel()
        if refresh_all:
            self.request()
        elif ticker not in self.cards:
            self.request((ticker,))
        elif self.plan.active or self.plan.pending or ticker in self.comparing:
            self.request(())

    def add_symbol(self):
        try:
            ticker = normalize_symbol(self.add_value.get())
        except ValueError as error:
            self.set_status(error_message(error), self.colors.gold)
            return
        self.add_value.set("")
        if ticker not in self.config["watchlist"]:
            self.config["watchlist"].append(ticker)
            self.rebuild_tiles()
        self.select(ticker, refresh_all=True)
        self.window.update_idletasks()
        self.reveal_watch_tile(self.tiles[ticker][0])

    def ask_remove(self, event, ticker):
        menu = tk.Menu(self.tiles[ticker][0], tearoff=False, bg=self.colors.raised, fg=self.colors.text)
        menu.add_command(label=self.t("ui.remove", ticker=ticker), command=lambda: self.remove_symbol(ticker))
        menu.bind("<Unmap>", lambda _event: menu.after_idle(menu.destroy))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            if menu.winfo_exists():
                menu.grab_release()

    def remove_symbol(self, ticker):
        if len(self.config["watchlist"]) <= 1 or ticker not in self.config["watchlist"]:
            return
        self.config["watchlist"].remove(ticker)
        self.cards.pop(ticker, None)
        self.errors.pop(ticker, None)
        self.comparing.discard(ticker)
        if self.selected == ticker:
            self.selected = next(iter(self.config["watchlist"]), None)
        self.config["selected_symbol"] = self.selected
        self.forecast.sync()
        self.persist()
        self.rebuild_tiles()
        self.paint_panel()
        self.request()

    def paint_tiles(self, symbols=None):
        for ticker in self.tiles if symbols is None else symbols:
            if ticker not in self.tiles:
                continue
            frame, name, price, flip_label, change_label, badge = self.tiles[ticker]
            card = self.cards.get(ticker)
            selected = ticker == self.selected
            bg = self.colors.selected if selected else self.colors.card
            frame.configure(bg=bg, highlightbackground=self.colors.blue if selected else self.colors.rule)
            for item in (name, price, flip_label.master, flip_label, change_label):
                item.configure(bg=bg)
            if card:
                flip, state, tint, _, _ = board.read_view(card, self.colors)
                change = card.get("change_pct")
                price.configure(text=board.display_price(card["spot"]))
                change_label.configure(text=f"{change:+.2f}%" if change is not None else "")
                flip_label.configure(text=f"Flip  {board.display_price(flip.estimate)}" if flip else "Flip  —")
                badge_bg = self.colors.up_bg if tint == self.colors.up_text else self.colors.down_bg if tint == self.colors.down_text else self.colors.raised
                label = self.t("badge.demo", state=self.t(state)) if card["provider"] == "demo" else self.t(state)
                if ticker in self.errors:
                    label, tint, badge_bg = self.t("status.stale"), self.colors.gold, self.colors.raised
                badge.configure(text=label, fg=tint, bg=badge_bg)
            else:
                price.configure(text="—")
                change_label.configure(text="")
                flip_label.configure(text="Flip  —")
                badge.configure(text=self.t("status.no_quote" if ticker in self.errors else "status.wait_quote"), fg=self.colors.muted, bg=self.colors.raised)

    def paint_panel(self):
        self.crowding.refresh()
        has_levels = any(panel and panel["levels"]
                         for panel in (self.cards.get(self.selected, {}).get("front"),
                                       self.cards.get(self.selected, {}).get("all")))
        self.export_button.configure(state="normal" if has_levels else "disabled")
        if self.provider == "yahoo" and not self.config["yahoo"]["allow_network"]:
            self.auth_bar.grid()
        else:
            self.auth_bar.grid_remove()
        card = self.cards.get(self.selected)
        self.copy_button.configure(state="normal" if card else "disabled")
        self.refresh_button.configure(state="normal" if self.selected else "disabled")
        self.title.configure(text=self.selected or self.t("status.watch_empty"))
        if not card:
            self.quote_meta.configure(text="")
            for top, sub in self.key_tiles:
                top.configure(text="—")
                sub.configure(text="")
            notice = self.errors.get(self.selected, "status.wait_chain" if self.selected else "status.enter_symbol")
            self.summary.configure(text=self.t(notice))
            for item in (self.far, self.tech):
                item.configure(text="")
            self.chart_front.configure(text=self.t("chart.near"))
            self.chart_full.configure(text=self.t("chart.expiries"))
            self.draw_chart()
            return
        symbol, spot = card["symbol"], card["spot"]
        stamp = datetime.fromisoformat(card["quote_at"] or card["captured"]).astimezone(self.zone)
        stamp_label = self.t("quote.timestamp" if card["quote_at"] else "quote.captured")
        tz_label = self.t("quote.shanghai") if self.zone.key == "Asia/Shanghai" else stamp.tzname()
        self.title.configure(text=f"{symbol}  {board.display_price(spot)}")
        self.quote_meta.configure(text=f"{self.t(card['source'])} · {self.t(card['kind'])} · {stamp_label} {stamp:%m-%d %H:%M} {tz_label}")
        flip, state, color, positive, negative = board.read_view(card, self.colors)
        front, whole = card["front"], card["all"]
        flip_top, flip_note = self.key_tiles[0]
        if flip:
            distance = board.distance_pct(spot, flip)
            flip_top.configure(text=board.display_price(flip.estimate))
            distance_text = self.t("level.distance", distance=f"{distance:+.2f}%")
            flip_note.configure(text=f"{distance_text} · {self.t(state)}", fg=color)
        else:
            flip_top.configure(text=self.t("level.no_flip"))
            flip_note.configure(text=self.t(state), fg=color)
        for (top, sub), points in zip(self.key_tiles[1:], (positive, negative)):
            top.configure(text=board.level_text(points[0]) if points else self.t("level.no_near"))
            range_label = self.t("level.near_band", percent=f"{card['near']:.0%}")
            sub.configure(text=board.level_text(points[1]) if len(points) > 1 else range_label, fg=self.colors.muted)

        self.summary.configure(text="\n".join(board.trader_summary(card, translate=self.t)))
        far = board.far_walls(whole["levels"], spot, card["near"]) if whole else (None, None)
        distant = [f"{self.t(side)} {board.level_text(point)}"
                   for side, point in zip(("level.above", "level.below"), far) if point is not None]
        extra = self.t("level.far", levels=" / ".join(distant)) if distant else ""
        alerts = [self.t(w) for w in card["warnings"]]
        if whole and whole["captured"] != card["captured"] and symbol not in self.errors:
            alerts.append(self.t("chart.stale"))
        if symbol in self.errors:
            alerts.append(self.t("status.stale") + " · " + self.t(self.errors[symbol]))
        if any(p and p["valid"] < p["expected"] for p in (front, whole)):
            alerts.append(self.t("chart.incomplete"))
        self.far.configure(text=" · ".join(filter(None, [*alerts, extra])),
                           fg=self.colors.gold if alerts else self.colors.muted)
        if alerts or extra:
            self.far.grid()
        else:
            self.far.grid_remove()
        self.chart_front.configure(text=board.scope_title(front, self.t))
        if whole:
            captured = datetime.fromisoformat(whole["captured"]).astimezone(self.zone)
            self.chart_full.configure(text=f"{board.scope_title(whole, self.t)} · {captured:%H:%M}")
        else:
            self.chart_full.configure(text=self.t("status.unavailable" if symbol in self.errors else "chart.pending"))
        coverage = self.t("chart.left", valid=f"{front['valid']:,}", expected=f"{front['expected']:,}")
        if whole:
            coverage += " · " + self.t("chart.right", valid=f"{whole['valid']:,}", expected=f"{whole['expected']:,}")
        source = self.t("chart.model") if card["provider"] == "yahoo" and has_levels else self.t(card["source"])
        info = [source, self.t("chart.legend"), self.t("chart.units"), self.t("chart.coverage", coverage=coverage)]
        info.extend(alerts)
        self.tech.configure(text=" ".join(info))

        self.draw_chart()

    def toggle_details(self):
        self.details = not self.details
        if self.details:
            self.tech.grid()
        else:
            self.tech.grid_remove()

    def toggle_comparison(self):
        if not self.selected:
            return
        if self.selected in self.comparing:
            self.comparing.remove(self.selected)
            self.tab = "front"
            card = self.cards.get(self.selected)
            if card:
                card["all"] = None
        else:
            self.comparing.add(self.selected)
            self.tab = "all"
        self.paint_panel()
        self.request(())

    def show_tab(self, scope):
        if self.selected in self.comparing and self.chart.winfo_width() < 900:
            self.tab = scope
            self.draw_chart()

    def resize(self, _event):
        if self.resize_job is None:
            self.resize_job = self.window.after(16, self.draw_chart)

    def draw_chart(self):
        if self.resize_job is not None:
            self.window.after_cancel(self.resize_job)
            self.resize_job = None
        card = self.cards.get(self.selected)
        compare = self.selected in self.comparing
        split = compare and self.chart.winfo_width() >= 900
        scopes = ("front", "all") if split else (self.tab if compare else "front",)
        self.compare_button.configure(text="×" if compare else self.t("chart.compare"), width=2 if compare else 0,
                                      state="normal" if self.selected else "disabled")
        if compare:
            self.chart_front.grid_configure(columnspan=1)
            self.chart_full.grid(row=0, column=1, sticky="ew")
        else:
            self.chart_full.grid_remove()
            self.chart_front.grid_configure(columnspan=2)
        for scope, widget in (("front", self.chart_front), ("all", self.chart_full)):
            active = compare and not split and scope == self.tab
            widget.configure(style="Active.TButton" if active else "Chart.TButton",
                             takefocus=compare and not split,
                             cursor="hand2" if compare and not split else "arrow")
        empty = "status.unavailable" if self.selected in self.errors or (card and not card["front"]["levels"]) else "status.wait_chart"
        distribution = self.forecast.draw(card, compare)
        if card:
            self.chart_front.configure(text=self.t("p.profile") if distribution else board.scope_title(card["front"], self.t))
        self.chart.show(card, scopes, self.t(empty), distribution)

    def set_status(self, text, color):
        self.last_status = (text, color)
        self.status.set(self.t(text))
        self.lamp.itemconfigure(self.lamp_dot, fill=color)

    def change_language(self, _event=None):
        language = next(code for code, name in LOCALES.items() if name == self.chosen_language.get())
        self.config["language"] = language
        if language == self.t.language:
            self.persist()
            return
        self.t = Translator(language)
        self.font = screen_font(self.window, language)
        self.window.title(f"{self.t('app.title')} v{__version__}")
        self.rebuild_appearance()

    def toggle_theme(self):
        old = self.colors
        self.colors = old.other()
        self.config["theme"] = self.colors.name
        message, color = self.last_status
        role = next((name for name in ("up_text", "down_text", "gold") if getattr(old, name) == color), "muted")
        self.last_status = message, getattr(self.colors, role)
        self.rebuild_appearance()

    def rebuild_appearance(self):
        self.window.configure(bg=self.colors.ground)
        scroll = self.watch_canvas.yview()[0]
        for job in ("resize_job", "copy_job"):
            callback = getattr(self, job)
            if callback is not None:
                self.window.after_cancel(callback)
                setattr(self, job, None)
        self.content.destroy()
        self.chosen_provider.set(self.t(PROVIDER_LABELS[self.provider]))
        self.chosen_template.set(self.t(TEMPLATES[self.config["copy_template"]]))
        self.auto_text.set(self.t("ui.pause" if self.config["auto_refresh"] else "ui.resume"))
        self.build()
        self.set_status(*self.last_status)
        self.rebuild_tiles()
        self.watch_canvas.yview_moveto(scroll)
        self.paint_panel()
        self.paint_sentiment()
        self.updates.render_dialog()
        self.diagnostics.render_dialog()
        if self.sentiment_popup and self.sentiment_popup.winfo_exists() and self.sentiment_body:
            self.sentiment_popup.title(self.t("cnn.title"))
            self.sentiment_popup.configure(bg=self.colors.panel)
            self.sentiment_body.configure(bg=self.colors.panel)
            self.draw_sentiment_detail()
        self.persist()

    def change_source(self, _event=None):
        provider = next(name for name, label in PROVIDER_LABELS.items() if self.t(label) == self.chosen_provider.get())
        self.set_provider(provider)

    def set_provider(self, provider):
        self.provider = provider
        self.chosen_provider.set(self.t(PROVIDER_LABELS[provider]))
        self.config["provider"] = provider
        self.cards.clear()
        self.errors.clear()
        self.plan.reset()
        self.forecast.sync()
        self.next_expiry = None
        self.crowding.prune()
        self.persist()
        self.paint_tiles()
        self.paint_panel()
        self.request()

    def enable_yahoo(self):
        if self.confirm(self.t("ui.enable_yahoo"), self.t("ui.enable_yahoo_question")):
            self.config["yahoo"]["allow_network"] = True
            self.set_provider("yahoo")

    def confirm(self, title, description):
        popup = tk.Toplevel(self.window, bg=self.colors.panel)
        popup.title(title)
        popup.transient(self.window)
        popup.resizable(False, False)
        body = tk.Frame(popup, bg=self.colors.panel)
        body.pack(fill="both", padx=15, pady=13)
        result = False

        def close(confirmed=False):
            nonlocal result
            result = confirmed
            popup.destroy()

        self.label(body, description, size=10, justify="left", wraplength=410).pack(fill="x", pady=(0, 10))
        yes = self.button(body, self.t("dialog.yes"), lambda: close(True), True)
        yes.pack(side="right")
        self.button(body, self.t("dialog.no"), close).pack(side="right", padx=(0, 6))
        popup.bind("<Escape>", lambda _event: close())
        popup.bind("<Return>", lambda _event: close(True))
        popup.protocol("WM_DELETE_WINDOW", close)
        popup.grab_set()
        yes.focus_set()
        self.window.wait_window(popup)
        return result

    def change_template(self, _event=None):
        self.config["copy_template"] = next(name for name, label in TEMPLATES.items()
                                            if self.t(label) == self.chosen_template.get())
        self.persist()

    def request(self, symbols=None, *, manual=False):
        if self.updates.installing or self.updates.installed:
            return
        watchlist = self.config["watchlist"]
        card = self.cards.get(self.selected)
        compare = self.selected in self.comparing
        if compare and symbols == () and card and card["all"]:
            # Switching back to a fresh comparison is a cache hit. A newer near
            # quote, a previous failure or an expired refresh interval needs work.
            age = (datetime.now(NY) - datetime.fromisoformat(card["all"]["captured"])).total_seconds()
            compare = (card["all"]["captured"] != card["captured"] or self.selected in self.errors
                       or self.selected in self.plan.pending or age >= self.config["refresh_seconds"])
        self.plan.schedule(watchlist, self.selected, watchlist if symbols is None else symbols, compare, manual)
        self.dispatch()
        if self.tick_job is not None and self.plan.active and not self.tick_fast:
            self.tick_fast = True
            self.window.after_cancel(self.tick_job)
            self.tick_job = self.window.after(16, self.tick)

    def dispatch(self):
        if self.updates.installing or self.updates.installed:
            return
        if self.plan.active:
            return
        options = self.config | {"_runtime_data_dir": self.settings.data_dir}
        job = self.plan.take(self.provider, options, self.selected)
        if job:
            self.set_status(message("status.fetching", ticker=job.symbol), self.colors.gold)
            self.worker.requests.put(job)
        elif self.selected in self.errors:
            self.set_status(self.errors[self.selected], self.colors.down_text)
        elif not self.selected:
            self.set_status("status.watch_empty", self.colors.gold)
        elif self.errors:
            self.set_status("status.partial", self.colors.gold)
        elif self.provider == "demo" or not self.config["yahoo"]["allow_network"]:
            self.set_status("provider.demo" if self.provider == "yahoo" else "status.offline", self.colors.gold)
        else:
            self.set_status("status.ready", self.colors.up_text)

    def refresh(self):
        if self.selected:
            self.forecast.sync(manual=True)
            self.request((self.selected,), manual=True)

    def toggle(self):
        self.config["auto_refresh"] = not self.config["auto_refresh"]
        self.forecast.sync()
        self.auto_text.set(self.t("ui.pause" if self.config["auto_refresh"] else "ui.resume"))
        self.more_menu.entryconfigure(self.auto_index, label=self.auto_text.get())
        self.persist()
        if self.config["auto_refresh"]:
            self.request()

    def auto_poll(self):
        if self.config["auto_refresh"] and self.plan.active is None and self.config["watchlist"]:
            self.request()
        self.auto_job = self.window.after(int(self.config["refresh_seconds"] * 1000), self.auto_poll)

    def export_font(self):
        # Tk's private macOS system font name cannot be resolved by Matplotlib.
        if self.window.tk.call("tk", "windowingsystem") == "aqua":
            return {"zh-CN": "PingFang SC", "zh-TW": "PingFang TC", "ja": "Hiragino Sans",
                    "ko": "Apple SD Gothic Neo"}.get(self.t.language, "Helvetica Neue")
        return self.font

    def export_board(self):
        card = self.cards.get(self.selected)
        if not card:
            return
        path = filedialog.asksaveasfilename(parent=self.window, title=self.t("ui.export"),
                                           initialfile=f"GEX-{self.selected}.png",
                                           defaultextension=".png", filetypes=[("PNG", "*.png")])
        if not path:
            return
        card = self.cards.get(self.selected)
        if not card:
            return
        headings = [board.scope_title(card["front"], self.t)]
        if self.selected in self.comparing and card["all"]:
            headings.append(self.chart_full.cget("text"))
        else:
            card = {**card, "all": None}
        labels = ("level.flip", "level.positive", "level.negative")
        metrics = [(self.t(label), top.cget("text"), sub.cget("text"))
                   for label, (top, sub) in zip(labels, self.key_tiles)]
        watchlist = [(symbol, tile[2].cget("text"), tile[4].cget("text")) for symbol, tile in self.tiles.items()]
        try:
            save_board(path, self.colors, board.dashboard_chart(card, self.colors, dpi=250),
                       title=self.title.cget("text"), meta=self.quote_meta.cget("text"), metrics=metrics,
                       headings=headings,
                       summary=self.summary.cget("text"), footer=self.tech.cget("text"),
                       watchlist_title=self.t("ui.watchlist"), watchlist=watchlist,
                       sentiment=f"{self.t('cnn.card_title')}  {self.sentiment_text.cget('text')}",
                       font_family=self.export_font())
        except (OSError, RuntimeError, ValueError):
            logging.exception("Dashboard export failed")
            self.set_status("status.export_failed", self.colors.down_text)
        else:
            self.set_status("status.export_saved", self.colors.up_text)

    def copy_report(self):
        card = self.cards.get(self.selected)
        if not card:
            return
        try:
            self.window.clipboard_clear()
            self.window.clipboard_append(board.clipboard_report(
                card, self.config["copy_template"], self.t, crowding=self.crowding.copy_reference()))
        except TclError:
            self.set_status("status.clipboard_failed", self.colors.down_text)
            return
        self.copy_button.configure(text=self.t("ui.copied"))
        if self.copy_job is not None:
            self.window.after_cancel(self.copy_job)
        self.copy_job = self.window.after(1500, self.reset_copy_button)

    def reset_copy_button(self):
        self.copy_job = None
        self.copy_button.configure(text=self.t("ui.copy"))

    def expire_comparisons(self, now: datetime):
        """Discard closed aggregates even while automatic refresh is paused."""
        self.next_expiry = None
        for symbol, card in self.cards.items():
            whole = card["all"]
            if not whole:
                continue
            if whole["expires_at"] <= now:
                card["all"] = None
                self.errors.setdefault(symbol, "chart.expired")
                self.paint_tiles((symbol,))
                if self.selected == symbol:
                    self.paint_panel()
            elif self.next_expiry is None or whole["expires_at"] < self.next_expiry:
                self.next_expiry = whole["expires_at"]

    def tick(self):
        self.tick_job = None
        try:
            result = self.worker.messages.get_nowait()
        except Empty:
            pass
        else:
            symbol = result.request.symbol
            if self.plan.finish(result) and symbol in self.tiles:
                if result.card:
                    card = result.card
                    if result.request.coverage == "near" and symbol in self.comparing:
                        card["all"] = board.previous_aggregate(card, self.cards.get(symbol))
                    whole = card["all"]
                    if whole and (self.next_expiry is None or whole["expires_at"] < self.next_expiry):
                        self.next_expiry = whole["expires_at"]
                    self.cards[symbol] = card
                    self.errors.pop(symbol, None)
                elif result.error:
                    self.errors[symbol] = result.error
                self.paint_tiles((symbol,))
                if symbol == self.selected:
                    self.paint_panel()
            self.dispatch()
        if self.next_expiry and (now := datetime.now(NY)) >= self.next_expiry:
            self.expire_comparisons(now)
        if self.sentiment_feed:
            changed = False
            while True:
                try:
                    self.sentiment_value, self.sentiment_state = self.sentiment_feed.messages.get_nowait()
                    changed = True
                except Empty:
                    break
            if changed:
                self.paint_sentiment()
                if self.sentiment_popup and self.sentiment_popup.winfo_exists():
                    self.draw_sentiment_detail()
        self.forecast.tick()
        self.crowding.tick()
        self.updates.tick()
        self.diagnostics.tick()
        self.tick_fast = self.plan.active is not None
        self.tick_job = self.window.after(16 if self.tick_fast else 250, self.tick)

    def paint_sentiment(self):
        value = self.sentiment_value
        if value:
            change = f" ({delta_text(value.change)})" if value.change is not None else ""
            self.sentiment_text.configure(text=f"{value.score:.1f} · {self.t(value.rating)}{change}", fg=self.colors.text)
        else:
            self.sentiment_text.configure(text=self.t(self.sentiment_state), fg=self.colors.muted)
        cached = value and self.sentiment_state == "cnn.cached"
        packed = bool(self.sentiment_cache_badge.winfo_manager())
        if cached and not packed:
            self.sentiment_cache_badge.pack(fill="x", padx=8, before=self.sentiment_bar)
        elif packed and not cached:
            self.sentiment_cache_badge.pack_forget()
        canvas = self.sentiment_bar
        canvas.delete("all")
        width = max(12, canvas.winfo_width() - 3)
        for index, color in enumerate(MARKET_COLORS):
            canvas.create_rectangle(1 + width * index / 5, 4, width * (index + 1) / 5, 8,
                                    fill=color if value else self.colors.rule, outline="")
        if value:
            x = min(width, max(2, 1 + width * value.score / 100))
            canvas.create_line(x, 1, x, 11, fill=self.colors.text, width=2)

    def open_sentiment(self):
        if self.sentiment_popup and self.sentiment_popup.winfo_exists():
            self.sentiment_popup.lift()
            return
        self.sentiment_popup = tk.Toplevel(self.window, bg=self.colors.panel)
        self.sentiment_popup.title(self.t("cnn.title"))
        self.sentiment_popup.geometry("500x625")
        self.sentiment_popup.transient(self.window)
        self.sentiment_body = tk.Frame(self.sentiment_popup, bg=self.colors.panel)
        self.sentiment_body.pack(fill="both", expand=True, padx=16, pady=12)
        self.draw_sentiment_detail()

    def draw_sentiment_detail(self):
        body, value = self.sentiment_body, self.sentiment_value
        if body is None:
            return
        for widget in body.winfo_children():
            widget.destroy()
        self.label(body, self.t("cnn.title"), 14, bold=True).pack(fill="x", pady=(0, 5))
        gauge = tk.Canvas(body, width=325, height=154, bg=self.colors.panel, highlightthickness=0)
        gauge.pack()
        for i, color in enumerate(MARKET_COLORS):
            gauge.create_arc(55, 13, 275, 233, start=180 - 36 * (i + 1), extent=35,
                             style="arc", width=13, outline=color if value else self.colors.rule)
        if value:
            angle = math.pi * (1 - value.score / 100)
            gauge.create_line(165, 123, 165 + 86 * math.cos(angle), 123 - 86 * math.sin(angle),
                              fill=self.colors.text, width=2)
            gauge.create_oval(162, 120, 168, 126, fill=self.colors.text, outline="")
        gauge.create_text(55, 145, text="0", fill=self.colors.muted, font=(self.font, 9))
        gauge.create_text(275, 145, text="100", fill=self.colors.muted, font=(self.font, 9))
        if value:
            self.label(body, f"{value.score:.1f} · {self.t(value.rating)}", 12, bold=True).pack(anchor="center", pady=(0, 4))
            metrics = tk.Frame(body, bg=self.colors.raised)
            metrics.pack(fill="x", pady=(0, 7))
            for col, (label, prior) in enumerate(zip(("cnn.previous_close", "cnn.previous_week", "cnn.previous_month"),
                                                     (value.previous_close, value.previous_week, value.previous_month))):
                metrics.grid_columnconfigure(col, weight=1, uniform="sentiment")
                self.label(metrics, self.t(label), 8, fg=self.colors.muted, bg=self.colors.raised).grid(row=0, column=col, padx=4, pady=(4, 0))
                comparison = f"{prior:.1f} ({delta_text(value.score - prior)})" if prior is not None else "—"
                self.label(metrics, comparison, 9, bg=self.colors.raised).grid(row=1, column=col, padx=4, pady=(0, 4))
        else:
            self.label(body, self.t(self.sentiment_state), 11, fg=self.colors.muted).pack(anchor="center", pady=(0, 8))
        for name, state, score in value.indicators if value else ((key, "cnn.unknown", None) for key in INDICATORS):
            row = tk.Frame(body, bg=self.colors.ground)
            row.pack(fill="x", pady=1)
            self.label(row, self.t(f"cnn.factor.{name}"), 9, bg=self.colors.ground).pack(side="left", padx=8, pady=3)
            text = f"{self.t(state)}  {score:.0f}" if score is not None else self.t(state)
            self.label(row, text, 9, fg=self.colors.muted, bg=self.colors.ground).pack(side="right", padx=8)
        if value:
            timestamp = datetime.fromisoformat(value.updated or value.fetched).astimezone(self.zone)
            tz_label = self.t("quote.shanghai") if self.zone.key == "Asia/Shanghai" else timestamp.tzname()
            self.label(body, f"{self.t(self.sentiment_state)} · {timestamp:%m-%d %H:%M} {tz_label}", 8, fg=self.colors.muted).pack(fill="x", pady=(7, 0))

    def close(self):
        if self.updates.installing:
            self.updates.open_dialog()
            return
        self.plan.reset()
        for job in (self.tick_job, self.resize_job, self.copy_job, self.auto_job):
            if job is not None:
                self.window.after_cancel(job)
        self.worker.close()
        self.crowding.feed.close()
        if self.sentiment_feed:
            self.sentiment_feed.stop.set()
        self.window.destroy()
