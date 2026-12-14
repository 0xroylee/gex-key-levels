"""Forecast collection shares the quote thread, provider cache and request pacing."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import logging
from pathlib import Path
from queue import Queue
from threading import Event
from time import monotonic

from .calibration import validate
from .history import History, Observation, Outcome, Record, horizon, observe, outcome, session
from .model import NY
from .probability import predict
from .providers import ProviderError, YahooProvider


@dataclass(frozen=True, slots=True)
class Tracking:
    selected: str
    core: tuple[str, ...]
    folder: Path
    auto: bool
    manual: bool = False
    replay: str = ""


@dataclass(frozen=True, slots=True)
class Timeline:
    context: Tracking
    days: list[str]
    records: list[Record]
    results: list[Outcome]
    error: bool = False


def demo_record(card):
    """Synthetic IV scenario from the demo panel. Never reaches SQLite."""
    front = card["front"]
    if not front["expiry"] or not front["levels"]:
        return None
    target = session(front["expiry"])
    at = target.opening + (target.closing-target.opening)//3
    day = target.day.isoformat()
    return predict(Observation(card["symbol"], at, at, target.opening, target.closing,
                               card["spot"], .22, day, .04, {day: front["levels"]},
                               {day: .22}, demo=True), {})


class Collector:
    def __init__(self):
        self.context: Tracking | None = None
        self.output: Queue[Timeline] = Queue(maxsize=1)
        self.current = None
        self.history: History | None = None
        self.next_chain = {}
        self.next_prices = {}
        self.last_prices = {}
        self.last_chain = {}
        self.models = {}
        self.retry = 0.
        self.pruned = None
        self.cancel = Event()

    def close(self):
        if self.history:
            self.history.close()
            self.history = None

    def set_context(self, context: Tracking | None):
        self.cancel.set()
        self.context = context

    def publish(self, context, days, records, results, error=False):
        if context is self.context and self.output.empty():
            self.output.put_nowait(Timeline(context, days, records, results, error))

    def load(self, ctx: Tracking, store: History, now: datetime, error=False):
        days = store.days(ctx.selected)
        day = ctx.replay or (days[0] if days else "")
        local = now.astimezone(NY).date().isoformat()
        # After hours default to the last completed session, with a preview in the date list.
        if not ctx.replay and day > local:
            day = next((d for d in days if d <= local), day)
        records = list(store.records(ctx.selected, day)) if day else []
        if records and not ctx.replay and records[-1].obs.phase == "live":
            records = [r for r in records if r.obs.phase == "live"]
        bars = store.bars(records[-1].obs) if records and records[-1].obs.closing <= now.timestamp() else {}
        results = [outcome(r.obs, bars) for r in records] if bars else []
        self.publish(ctx, days, records, results, error)

    def idle(self, source, now: datetime):
        ctx = self.context
        if not ctx or not isinstance(source, YahooProvider) or not self.output.empty():
            return
        if monotonic() < self.retry:
            return
        try:
            if self.history is None:
                self.history = History(ctx.folder)
                self.current = None
            self.collect(ctx, self.history, source, now)
        except Exception:
            logging.exception("Forecast collection unavailable")
            self.retry = monotonic() + 60
            self.publish(ctx, [], [], [], True)

    def collect(self, ctx: Tracking, store: History, source: YahooProvider, now: datetime):
        symbols = list(dict.fromkeys((ctx.selected, *ctx.core)))
        clock = int(now.timestamp())
        if now.date() != self.pruned:
            with store.db:
                store.prune(clock)
            self.pruned = now.date()
        if ctx is not self.current:
            promoted = self.current is None or self.current.selected != ctx.selected
            self.current = ctx
            self.cancel = Event()
            for cache in (self.models, self.next_chain, self.next_prices, self.last_prices, self.last_chain):
                for symbol in set(cache) - set(symbols):
                    del cache[symbol]
            if promoted:
                self.next_prices[ctx.selected] = min(self.last_prices.get(ctx.selected, 0) + 60,
                                                     self.next_prices.get(ctx.selected, 0))
                self.next_chain[ctx.selected] = min(self.last_chain.get(ctx.selected, 0) + 300,
                                                    self.next_chain.get(ctx.selected, 0))
            if ctx.manual or (promoted and not ctx.auto):
                self.next_chain[ctx.selected] = 0
            self.load(ctx, store, now)
            return
        target = horizon(now)
        live = target.opening <= clock < target.closing
        pre = now.astimezone(NY).date() == target.day and clock < target.opening
        for symbol in symbols:
            selected = symbol == ctx.selected
            if not ctx.auto and not selected:
                continue
            # Keep checking for final bars after the close and on the next startup.
            prices_due = self.next_prices.get(symbol, 0)
            if ctx.auto and clock >= prices_due:
                self.last_prices[symbol] = clock
                delay = (60 if selected else 900) if live else 1800
                self.next_prices[symbol] = min(clock + delay, target.closing + 65 if live else target.opening)
                try:
                    rows = source.minutes(symbol, "1d" if live and prices_due else "5d")
                    if self.cancel.is_set():
                        return
                    with store.db:
                        store.prices(symbol, rows, int(now.timestamp()))
                    if selected and not ctx.replay:
                        self.load(ctx, store, now)
                except ProviderError:
                    logging.info("Minute bars unavailable for %s", symbol)
                return
            due = self.next_chain.get(symbol, 0)
            if clock < due or (not ctx.auto and due != 0):
                continue
            if not live and not pre and not selected:
                continue
            self.last_chain[symbol] = clock
            delay = (300 if selected else 900) if live or pre else 3600
            self.next_chain[symbol] = min(clock + delay, target.closing if live else target.opening)
            source.cancelled = self.cancel
            try:
                chain = source.forecast_snapshot(symbol, now, (target.day, target.weekly))
                if self.cancel.is_set():
                    return
                # Capture after the last request. Never backdate a slow response.
                received = datetime.now(NY)
                obs = observe(chain, target, received, source.analysis)
                if obs is not None:
                    cached = self.models.get(symbol)
                    if not cached or cached[0] != obs.day:
                        self.models[symbol] = obs.day, validate(store, symbol, obs.day)
                    record = predict(obs, self.models[symbol][1])
                    if not self.cancel.is_set():
                        with store.db:
                            store.save(record)
                if selected and not ctx.replay:
                    self.load(ctx, store, received, obs is None)
            except ProviderError:
                if selected and not ctx.replay:
                    self.load(ctx, store, now, True)
            return
