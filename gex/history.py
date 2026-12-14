"""Local observations. All timestamps are UTC epoch seconds, sessions are New York dates."""
from __future__ import annotations

from contextlib import closing
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
import json
from math import isfinite
from pathlib import Path
import sqlite3
from statistics import median

from .config import normalize_symbol
from .model import NY, ChainSnapshot, market_session, scope

MODES = ("close", "touch", "range")
Minute = tuple[int, float, float, float, float]


@dataclass(frozen=True, slots=True)
class Session:
    day: date
    opening: int
    closing: int
    weekly: date


def session(day: date) -> Session:
    """Next open session on/after day. Holiday Fridays roll back to the final trading day."""
    while not (hours := market_session(day)):
        day += timedelta(days=1)
    friday = day + timedelta(days=4 - day.weekday())
    while friday > day and not market_session(friday):
        friday -= timedelta(days=1)
    return Session(day, int(hours[0].timestamp()), int(hours[1].timestamp()), friday)


def horizon(now: datetime) -> Session:
    day = now.astimezone(NY).date()
    target = session(day)
    return session(day + timedelta(days=1)) if now.timestamp() >= target.closing else target


@dataclass(frozen=True, slots=True)
class Observation:
    symbol: str
    at: int
    quote: int
    opening: int
    closing: int
    spot: float
    iv: float
    expiry: str
    carry: float
    # Each expiry appears once, including when Friday is also 0DTE.
    levels: dict[str, list[tuple[float, float]]]
    ivs: dict[str, float]
    previous: float | None = None
    first: float | None = None
    demo: bool = False

    @property
    def day(self) -> str:
        return datetime.fromtimestamp(self.closing, NY).date().isoformat()

    @property
    def phase(self) -> str:
        return "demo" if self.demo else "preview" if self.at < self.opening else "live"


def observe(snapshot: ChainSnapshot, target: Session, now: datetime, analysis: dict) -> Observation | None:
    stamp = snapshot.quote_at
    if not stamp or not stamp.tzinfo or now.timestamp() >= target.closing:
        return None
    live = now.timestamp() >= target.opening
    if not 0 <= (now - stamp).total_seconds() <= (900 if live else 4 * 86400):
        return None
    if live and stamp.timestamp() < target.opening:
        return None
    levels, ivs = {}, {}
    for expiry in dict.fromkeys((target.day, target.weekly)):
        if expiry not in snapshot.loaded:
            continue
        key = expiry.isoformat()
        levels[key] = scope(snapshot, "", expiry)["levels"]
        samples = snapshot.iv_samples.get(expiry, [])
        # Require usable near-the-money quotes on both sides.
        sides = []
        for side in ("C", "P"):
            rows = sorted((abs(k / snapshot.spot - 1), iv) for k, s, iv in samples
                          if s == side and .005 <= iv <= 5 and abs(k / snapshot.spot - 1) <= .03)
            if rows:
                sides.append(median(iv for _, iv in rows[:3]))
        if len(sides) == 2:
            ivs[key] = median(sides)
    if not ivs:
        return None
    expiry = min(ivs)
    return Observation(snapshot.symbol, int(now.timestamp()), int(stamp.timestamp()), target.opening,
                       target.closing, snapshot.spot, ivs[expiry], expiry,
                       analysis["risk_free_rate"] - analysis["dividend_yield"], levels, ivs,
                       snapshot.previous_close, snapshot.opening if live else None)


@dataclass(frozen=True, slots=True)
class Score:
    days: int = 0
    tested: int = 0
    baseline: float | None = None
    candidate: float | None = None
    calibration: float | None = None
    coefficient: float | None = None


@dataclass(frozen=True, slots=True)
class Record:
    obs: Observation
    scores: dict[str, Score] = field(default_factory=dict)
    predictions: dict = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Outcome:
    close: float | None
    low: float | None
    high: float | None


def outcome(obs: Observation, bars: dict[int, Minute]) -> Outcome:
    # Never count a pre-forecast high or low from a partly elapsed minute.
    start = max(obs.opening, (obs.at + 59) // 60 * 60)
    last = bars.get(obs.closing - 60)
    missing = Outcome(last[4] if last else None, None, None)
    if not last or start >= obs.closing:
        return missing
    rows = [bars[t] for t in range(start, obs.closing, 60) if t in bars]
    if len(rows) * 60 != obs.closing - start:
        return missing
    return Outcome(last[4], min(r[3] for r in rows), max(r[2] for r in rows))


def valid_bar(row: Minute) -> bool:
    t, o, h, l, c = row
    return (type(t) is int and t % 60 == 0 and all(isfinite(x) and x > 0 for x in (o, h, l, c))
            and l <= min(o, c) <= max(o, c) <= h)


class History:
    """Single worker connection. Committed predictions are append-only."""
    def __init__(self, folder: Path):
        folder.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(folder / "forecasts.sqlite3", timeout=3)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS frames(
              symbol TEXT, day TEXT, at INTEGER, payload TEXT, PRIMARY KEY(symbol, day, at));
            CREATE TABLE IF NOT EXISTS minutes(
              symbol TEXT, at INTEGER, o REAL, h REAL, l REAL, c REAL, PRIMARY KEY(symbol, at));
        """)

    def close(self):
        self.db.close()

    def save(self, record: Record):
        o = record.obs
        if o.demo:
            raise ValueError("Synthetic observations are never stored")
        payload = json.dumps(asdict(record), allow_nan=False, separators=(",", ":"))
        self.db.execute("INSERT OR IGNORE INTO frames VALUES(?,?,?,?)", (o.symbol, o.day, o.at, payload))

    def prices(self, symbol: str, rows: list[Minute], now: int):
        self.db.executemany("INSERT OR IGNORE INTO minutes VALUES(?,?,?,?,?,?)",
                            ((symbol, *row) for row in rows if valid_bar(row) and row[0] + 60 <= now))

    def days(self, symbol: str, before="9999-12-31", limit=90):
        return [r[0] for r in self.db.execute(
            "SELECT DISTINCT day FROM frames WHERE symbol=? AND day<? ORDER BY day DESC LIMIT ?",
            (symbol, before, limit))]

    def records(self, symbol: str, day: str):
        for (raw,) in self.db.execute(
                "SELECT payload FROM frames WHERE symbol=? AND day=? ORDER BY at", (symbol, day)):
            data = json.loads(raw)
            yield Record(Observation(**data["obs"]), {k: Score(**v) for k, v in data["scores"].items()},
                         data["predictions"])

    def representative(self, symbol: str, day: str):
        hours = session(date.fromisoformat(day))
        row = self.db.execute(
            "SELECT payload FROM frames WHERE symbol=? AND day=? AND at>=? AND at<? "
            "ORDER BY ABS(at-?), at LIMIT 1",
            (symbol, day, hours.opening, hours.closing, (hours.opening+hours.closing)//2)).fetchone()
        return Observation(**json.loads(row[0])["obs"]) if row else None

    def bars(self, obs: Observation) -> dict[int, Minute]:
        return {row[0]: row for row in self.db.execute(
            "SELECT at,o,h,l,c FROM minutes WHERE symbol=? AND at>=? AND at<?",
            (obs.symbol, obs.opening, obs.closing))}

    def prune(self, now: int):
        cutoff = now - 365 * 86400
        self.db.execute("DELETE FROM frames WHERE at<?", (cutoff,))
        self.db.execute("DELETE FROM minutes WHERE at<?", (cutoff,))


def imported(data: dict, now: int) -> Observation:
    obs = Observation(**data)
    target = session(date.fromisoformat(obs.day))
    allowed = {obs.day, target.weekly.isoformat()}
    if (normalize_symbol(obs.symbol) != obs.symbol or obs.demo or obs.opening != target.opening
            or obs.closing != target.closing or not obs.opening <= obs.at < obs.closing <= now
            or not obs.opening <= obs.quote <= obs.at or obs.at - obs.quote > 900
            or not all(type(t) is int for t in (obs.at, obs.quote, obs.opening, obs.closing))
            or not .005 <= obs.iv <= 5 or not 0 < obs.spot < 1e10 or not -.3 <= obs.carry <= 1
            or not obs.ivs or obs.expiry != min(obs.ivs) or obs.ivs[obs.expiry] != obs.iv
            or not obs.ivs.keys() <= obs.levels.keys() <= allowed
            or any(not .005 <= iv <= 5 for iv in obs.ivs.values())
            or any(p is not None and not 0 < p < 1e10 for p in (obs.first, obs.previous))
            or any(not 0 < k < 1e10 or not isfinite(v) for rows in obs.levels.values() for k, v in rows)):
        raise ValueError("Invalid historical observation")
    return obs


def import_history(path: Path, folder: Path, now: int) -> int:
    """Import completed observations and minute bars only, never supplied model weights."""
    with closing(History(folder)) as store, store.db, path.open(encoding="utf-8") as stream:
        for line, raw in enumerate(stream, 1):
            try:
                item = json.loads(raw)
                if "minute" in item:
                    row = tuple(item["minute"])
                    if not valid_bar(row) or row[0] + 60 > now:
                        raise ValueError
                    store.prices(normalize_symbol(item["symbol"]), [row], now)
                else:
                    store.save(Record(imported(item["observation"], now)))
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError, IndexError) as exc:
                raise ValueError(f"Invalid history on line {line}") from exc
        return store.db.total_changes
