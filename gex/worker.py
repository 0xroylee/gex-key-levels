"""One paced quote provider. Tk owns scheduling and all displayed cards."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime
import logging
from queue import Empty, Queue
from threading import Event, Thread
from typing import Literal

from .collector import Collector
from .i18n import Message, error_message
from .presentation import BoardCard, board_data
from .providers import OptionChainProvider, ProviderError, YahooProvider, make_provider


@dataclass(frozen=True, slots=True)
class Refresh:
    provider: str
    settings: dict
    symbol: str
    coverage: Literal["near", "all"]
    manual: bool = False
    cancelled: Event = field(default_factory=Event)


@dataclass(frozen=True, slots=True)
class Result:
    request: Refresh
    card: BoardCard | None = None
    error: Message | None = None


class RefreshPlan:
    """Main-thread queue. Keep one active request, one near per symbol and one comparison."""

    def __init__(self):
        self.pending: dict[str, bool] = {}
        self.aggregate: str | None = None
        self.active: Refresh | None = None

    def reset(self):
        if self.active:
            self.active.cancelled.set()
        self.pending.clear()
        self.aggregate = None

    def schedule(self, watchlist, selected, symbols, compare, manual=False):
        allowed = set(watchlist)
        self.pending = {s: m for s, m in self.pending.items() if s in allowed}
        self.aggregate = selected if compare and selected in allowed else None
        job = self.active
        if job and (job.symbol not in allowed or (job.coverage == "all" and job.symbol != self.aggregate)):
            job.cancelled.set()
        for symbol in symbols:
            if symbol not in allowed:
                continue
            if job and not job.cancelled.is_set() and job.symbol == symbol and not manual:
                continue
            self.pending[symbol] = manual or self.pending.get(symbol, False)
        if job and job.coverage == "all" and not job.cancelled.is_set() and not manual:
            self.aggregate = None

    def take(self, provider, settings, selected) -> Refresh | None:
        if self.active:
            return None
        if selected in self.pending:
            symbol = selected
        elif self.aggregate:
            symbol, self.aggregate = self.aggregate, None
            self.active = Refresh(provider, deepcopy(settings), symbol, "all")
            return self.active
        elif self.pending:
            symbol = next(iter(self.pending))
        else:
            return None
        self.active = Refresh(provider, deepcopy(settings), symbol, "near", self.pending.pop(symbol))
        return self.active

    def finish(self, result: Result) -> bool:
        if result.request is not self.active:
            return False
        self.active = None
        if result.request.cancelled.is_set():
            return False
        if result.error and self.aggregate == result.request.symbol:
            self.aggregate = None
        return True


class QuoteWorker:
    def __init__(self):
        self.collector = Collector()
        self.requests: Queue[Refresh | None] = Queue()
        self.messages: Queue[Result] = Queue()
        self.thread = Thread(target=self.run, daemon=True, name="gex-quotes")
        self.thread.start()

    def close(self):
        self.collector.set_context(None)
        self.requests.put(None)

    def run(self):
        source, key = None, None
        try:
            while True:
                try:
                    request = self.requests.get(timeout=.5 if self.collector.context else None)
                except Empty:
                    self.collector.idle(source, datetime.now(UTC))
                    continue
                if request is None:
                    return
                options = request.settings
                name = request.provider
                if name == "yahoo" and not options["yahoo"]["allow_network"]:
                    name = "demo"
                wanted = (name, options.get(name), options["analysis"])
                try:
                    if source is None or key != wanted:
                        if source:
                            source.close()
                            source = None
                        source = make_provider(name, options)
                        key = wanted
                    result = self.refresh(request, source)
                except ProviderError as error:
                    result = Result(request, error=error_message(error))
                except Exception as error:
                    logging.exception("Quote provider failed")
                    result = Result(request, error=error_message(error))
                self.messages.put(result)
        finally:
            self.collector.close()
            if source:
                source.close()

    @staticmethod
    def refresh(request: Refresh, source: OptionChainProvider) -> Result:
        if isinstance(source, YahooProvider):
            source.retain([*request.settings["watchlist"], *request.settings["tracking"]],
                          request.cancelled, request.settings["selected_symbol"])
        if request.cancelled.is_set():
            return Result(request)
        if request.manual:
            source.clear_rate_limit()
        snapshot = source.snapshot(request.symbol, datetime.now(UTC), request.coverage)
        if request.cancelled.is_set():
            return Result(request)
        return Result(request, board_data(snapshot, request.settings["analysis"], request.coverage == "all"))
