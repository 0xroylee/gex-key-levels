"""Read-only checks using public samples. Report only controlled fields, never raw errors."""
from dataclasses import dataclass
from datetime import datetime
from queue import Empty, Queue
import platform
import re
import socket
import ssl
from threading import Thread
from time import monotonic
from urllib.request import getproxies

from . import __version__, crowding, sentiment, updater
from .i18n import message
from .index_futures import chart, positive
from .model import NY, market_session, parse_date, scope
from .providers import YahooProvider


def market_state(now):
    now = now.astimezone(NY)
    if now.weekday() >= 5:
        return "diag.weekend"
    hours = market_session(now.date())
    if not hours:
        return "diag.holiday"
    return "diag.open" if hours[0] <= now < hours[1] else "diag.closed"


def proxy_state():
    proxies = getproxies()
    schemes = [key.upper() for key in ("http", "https", "all") if proxies.get(key)]
    return ", ".join(schemes) if schemes else message("diag.none")


def failure(error):
    """Inspect wrapped provider errors locally. Never copy an exception or its URL."""
    for _ in range(6):
        if error is None:
            break
        code = getattr(getattr(error, "response", None), "status_code", None)
        code = code or getattr(error, "code", None)
        detail = str(error).lower()
        if detail == "error.yahoo_sdk":
            return message("error.yahoo_sdk")
        if (code == 429 or detail == "error.yahoo_rate" or "rate limit" in detail
                or "too many requests" in detail or re.search(r"\b429\b", detail)):
            return message("diag.rate")
        if code == 407 or "proxyerror" in type(error).__name__.lower() or any(
            term in detail for term in ("proxyerror", "resolve proxy", "proxy connect", "proxy authentication",
                                        "tunnel connection failed", "connect to proxy")
        ):
            return message("diag.proxy_error")
        if isinstance(code, int) and 400 <= code < 600:
            return message("diag.http", status=code)
        if isinstance(error, ssl.SSLError) or any(x in detail for x in ("ssl", "certificate", "curl: (77)", "tls")):
            return message("diag.ssl")
        if isinstance(error, socket.gaierror) or any(x in detail for x in ("getaddrinfo", "resolve host", "name resolution")):
            return message("diag.dns")
        if isinstance(error, TimeoutError) or "timeout" in detail or "timed out" in detail:
            return message("diag.timeout")
        if detail in {"error.yahoo_fields", "error.yahoo_future", "error.yahoo_price",
                      "error.chain_empty", "error.yahoo_chain"} and not error.__cause__:
            return message(detail)
        cause = error.__cause__ or getattr(error, "reason", None) or error.__context__
        if not isinstance(cause, BaseException):
            if isinstance(error, (KeyError, IndexError, ValueError)) and detail != "error.yahoo_unavailable":
                return message("diag.invalid")
            break
        error = cause
    return message("diag.network")


def check_chain(config):
    provider = YahooProvider(config["yahoo"], config["analysis"])
    try:
        snap = provider.snapshot("SPY", datetime.now(NY), "near")
        expiry = snap.loaded[0]
        front = scope(snap, "chart.nearest", expiry)
        if not front["levels"]:
            raise ValueError("empty")
        return message("diag.contracts", date=expiry.isoformat(), count=front["valid"])
    finally:
        provider.close()


def check_future(symbol):
    meta = chart(symbol, "5m", "1d")["meta"]
    positive(meta["regularMarketPrice"])
    return datetime.fromtimestamp(meta["regularMarketTime"], NY).strftime("%m-%d %H:%M ET")


def check_release():
    metadata = updater.fetch_release_metadata()
    if not isinstance(metadata, dict) or not metadata.get("tag_name"):
        raise ValueError("invalid release")
    return ""


def dated(data):
    date = parse_date(data.get("date"))
    return date.isoformat() if date else ""


def checks(config, provider, cnn_enabled, now):
    jobs = {
        "diag.market": lambda: message(market_state(now)),
        "diag.proxy": proxy_state,
    }
    if provider == "demo":
        return jobs
    if config["yahoo"]["allow_network"]:
        jobs.update({
            "diag.chain": lambda: check_chain(config),
            "Yahoo · ES=F": lambda: check_future("ES=F"),
            "Yahoo · NQ=F": lambda: check_future("NQ=F"),
            "diag.stats": lambda: dated(crowding.fetch_yahoo("NVDA")),
        })
    jobs.update({
        "diag.volume": lambda: dated(crowding.fetch_short_volume("SPY")),
        "diag.interest": lambda: dated(crowding.fetch_short_interest("SPY")),
        "CFTC · ES": lambda: dated(crowding.fetch_cot("ES")),
        "CFTC · NQ": lambda: dated(crowding.fetch_cot("NQ")),
    })
    if cnn_enabled:
        jobs["CNN"] = lambda: dated({"date": sentiment.fetch(config["sentiment"]).updated})
    jobs["GitHub Releases"] = check_release
    return jobs


@dataclass(frozen=True)
class Result:
    success: bool
    detail: object
    elapsed_ms: int


def probe(function):
    start = monotonic()
    try:
        detail = function()
        success = True
    except Exception as error:
        detail = failure(error)
        success = False
    return Result(success, detail, round((monotonic() - start) * 1000))


class Scan:
    """Each run owns its queue. A late response cannot alter a timed-out report."""
    def __init__(self, jobs, timeout=25):
        self.results = dict.fromkeys(jobs)
        self.events = Queue()
        self.timeout = timeout
        self.deadline = monotonic() + timeout
        for name, function in jobs.items():
            Thread(target=self.run, args=(name, function), daemon=True, name="gex-diagnostic").start()

    def run(self, name, function):
        self.events.put((name, probe(function)))

    @property
    def done(self):
        return all(self.results.values())

    def poll(self):
        changed = False
        while True:
            try:
                name, result = self.events.get_nowait()
            except Empty:
                break
            if self.results[name] is None:
                self.results[name] = result
                changed = True
        if monotonic() >= self.deadline:
            for name, result in self.results.items():
                if result is None:
                    self.results[name] = Result(False, message("diag.timeout"), self.timeout * 1000)
                    changed = True
        return changed


def report_lines(t, now, provider, results):
    system = platform.system()
    if system == "Darwin":
        system = "macOS"
    yield "heading", f"GEX v{__version__}  ·  {system} {platform.machine()}  ·  Python {platform.python_version()}"
    yield "normal", f"{now:%Y-%m-%d %H:%M %Z}  ·  {t('provider.' + provider)}"
    if "diag.chain" not in results:
        yield "error", t("diag.disabled")
    for name, result in results.items():
        label = t(name) if name.startswith("diag.") else name
        if result is None:
            yield "muted", f"{label}   ·   {t('diag.running')}"
            continue
        detail = result.detail if isinstance(result.detail, str) else t(result.detail)
        if name in ("diag.market", "diag.proxy") and result.success:
            yield "normal", f"{label}   ·   {detail}"
            continue
        status = t("diag.ok") if result.success else t("diag.fail")
        extra = f"  ·  {detail}" if detail else ""
        yield "ok" if result.success else "error", f"{status}   {label}{extra}  ·  {result.elapsed_ms} ms"
    yield "muted", t("diag.note")
