"""Conditional lognormal close and first passage probabilities in trading time."""
from __future__ import annotations

from dataclasses import dataclass
from math import ceil, erfc, exp, floor, fsum, isfinite, log, log10, pi, sqrt
from statistics import NormalDist

from .history import MODES, Observation, Record, Score
from .model import flip_nearby

NORMAL = NormalDist()
YEAR = 252 * 6.5 * 3600


def unit(p):
    return min(1., max(0., p))


def cdf(z):
    return .5 * erfc(-z / sqrt(2))


def weighted_cdf(z, weight):
    """exp(weight) * Phi(z), including tiny reflected tails."""
    if z < -30:
        inv = 1 / (z * z)
        value = weight - z * z / 2 - log(-z * sqrt(2 * pi)) + log(1 - inv + 3 * inv**2 - 15 * inv**3)
    else:
        value = weight + log(cdf(z))
    return exp(min(0., value))


@dataclass(frozen=True, slots=True)
class Law:
    spot: float
    drift: float  # cumulative log return
    spread: float  # standard deviation of log return

    def below(self, price: float):
        return cdf((log(price / self.spot) - self.drift) / self.spread) if price > 0 else 0.

    def band(self, low, high):
        return unit(self.below(high) - self.below(low))

    def central(self, mass=.68):
        width = self.spread * NORMAL.inv_cdf(.5 + mass / 2)
        return self.spot * exp(self.drift - width), self.spot * exp(self.drift + width)

    def touch(self, price: float):
        if price <= 0:
            return 0.
        distance = log(price / self.spot) / self.spread
        d = (self.drift if distance >= 0 else -self.drift) / self.spread
        a = abs(distance)
        return unit(cdf(d - a) + weighted_cdf(-d - a, 2 * a * d))

    def stay(self, low: float, high: float):
        """Integrate the two-absorbing-barrier heat kernel by reflected images."""
        if not 0 < low < self.spot < high:
            return 0.
        x = log(self.spot / low) / self.spread
        width = log(high / low) / self.spread
        d = self.drift / self.spread
        if width < .35:  # maximum survival < 5e-18
            return 0.

        def image(offset):
            a = -x - offset - d
            b = a + width
            if a > 0:
                a, b = -b, -a
            return weighted_cdf(b, d * offset) - weighted_cdf(a, d * offset)

        n = 2 + ceil((10 + abs(d)) / (2 * width))
        return unit(fsum(image(2 * k * width) - image(2 * k * width - 2 * x) for k in range(-n, n + 1)))


def combined(obs: Observation):
    values = {}
    for rows in obs.levels.values():
        for strike, exposure in rows:
            values[strike] = values.get(strike, 0.) + exposure
    return sorted(values.items())


def signal(obs: Observation):
    # Normalize within expiry so a large weekly book cannot swamp 0DTE.
    signals = []
    for rows in obs.levels.values():
        weighted = [v * exp(-abs(k / obs.spot - 1) / .02) for k, v in rows]
        gross = fsum(abs(v) for v in weighted)
        if gross:
            signals.append(fsum(weighted) / gross)
    return fsum(signals) / len(signals) if signals else None


def law(obs: Observation, coefficient=None) -> Law:
    years = (obs.closing - max(obs.at, obs.opening)) / YEAR
    if years <= 0 or not isfinite(obs.iv) or obs.iv <= 0 or obs.spot <= 0:
        raise ValueError("Missing forecast inputs")
    sigma = obs.iv
    if coefficient is not None:
        feature = signal(obs)
        if feature is None:
            raise ValueError("No gamma data")
        sigma *= exp(feature * coefficient)
    return Law(obs.spot, (obs.carry - .5 * sigma**2) * years, sigma * sqrt(years))


def laws(record: Record, mode: str):
    obs = record.obs
    score = record.scores.get(mode, Score())
    adjusted = None
    if score.coefficient is not None and signal(obs) is not None and obs.phase == "live":
        adjusted = law(obs, score.coefficient)
    return law(obs), adjusted


def walls(obs: Observation):
    rows = combined(obs)
    upper = max(((k, v) for k, v in rows if k > obs.spot and v > 0), key=lambda r: r[1], default=None)
    lower = min(((k, v) for k, v in rows if k < obs.spot and v < 0), key=lambda r: r[1], default=None)
    return (lower[0], upper[0]) if lower and upper else None


def price_bands(obs: Observation, interval="auto"):
    """Interior bins only. The view reports the omitted tail mass separately."""
    if interval == "strike":
        strikes = sorted((k for k, _ in combined(obs)), key=lambda k: abs(k - obs.spot))[:23]
        strikes.sort()
        edges = [(a + b) / 2 for a, b in zip(strikes, strikes[1:])]
        return [(a, b, k) for a, b, k in zip(edges, edges[1:], strikes[1:])]
    if interval == "auto":
        raw = obs.spot * law(obs).spread / 4
        scale = 10 ** floor(log10(raw))
        step = min((n * scale for n in (1, 1.25, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10)), key=lambda v: abs(raw - v))
    else:
        step = float(interval)
    index = floor(obs.spot / step)
    return [(i * step, (i + 1) * step, (i + .5) * step) for i in range(max(0, index - 10), index + 11)]


def events(obs: Observation, mode: str):
    """Fixed IV-relative validation grid, independent of fitted coefficients or UI controls."""
    scale = law(obs).spread
    bounds = [(obs.spot * exp(-k * scale), obs.spot * exp(k * scale)) for k in (.5, 1, 1.5)]
    if mode == "touch":
        return [(v, v) for pair in bounds for v in pair]
    return bounds


def chance(model: Law, mode: str, low: float, high: float):
    if mode == "touch":
        return model.touch(low)
    return model.stay(low, high) if mode == "range" else model.band(low, high)


def predict(obs: Observation, scores: dict[str, Score]) -> Record:
    record = Record(obs, scores)
    flip = flip_nearby(dict(combined(obs)), obs.spot)
    predictions = {"version": 1, "flip": flip.estimate if flip else None, "walls": walls(obs)}
    for mode in MODES:
        baseline, adjusted = laws(record, mode)
        predictions[mode] = [[lo, hi, chance(baseline, mode, lo, hi),
                              chance(adjusted, mode, lo, hi) if adjusted else None]
                             for lo, hi in events(obs, mode)]
    return Record(obs, scores, predictions)


@dataclass(frozen=True, slots=True)
class Row:
    price: float
    low: float
    high: float
    iv: float
    gex: float | None

    @property
    def value(self):
        return self.iv if self.gex is None else self.gex


@dataclass(frozen=True, slots=True)
class Profile:
    record: Record
    mode: str
    rows: list[Row]
    limits: tuple[float, float]
    bounds: tuple[float, float] | None


def profile(record: Record, mode: str, interval="auto", method="walls", custom=None) -> Profile:
    obs = record.obs
    base, fitted = laws(record, mode)
    bands = price_bands(obs, interval)
    bounds = walls(obs) if method == "walls" else custom
    if bounds and not 0 < bounds[0] < obs.spot < bounds[1]:
        bounds = None
    if mode == "range":
        candidates = []
        if method == "walls":
            levels = combined(obs)
            lower = sorted((k for k, v in levels if k < obs.spot and v < 0), reverse=True)
            upper = sorted(k for k, v in levels if k > obs.spot and v > 0)
            candidates = list(zip(lower[:10], upper[:10]))
        elif method == "symmetric":
            bounds = bounds or (obs.spot*.99, obs.spot*1.01)
            candidates = [(obs.spot * (1 - n/100), obs.spot * (1 + n/100))
                          for n in (.25, .5, .75, 1, 1.5, 2, 2.5, 3, 4, 5)]
        if bounds and bounds not in candidates:
            candidates.append(bounds)
        bands = [(a, b, b) for a, b in sorted(candidates, key=lambda p: p[1] - p[0])]
    elif mode == "touch":
        bands = [(k, k, k) for _, _, k in bands]
    rows = [Row(k, a, b, chance(base, mode, a, b), chance(fitted, mode, a, b) if fitted else None)
            for a, b, k in bands]
    if mode == "range" or not rows:
        limits = (obs.spot * .94, obs.spot * 1.06)
    else:
        step = (rows[-1].price - rows[0].price) / max(1, len(rows)-1) or obs.spot * .01
        limits = (max(0., min(rows[0].low, obs.spot) - step * .6), max(rows[-1].high, obs.spot) + step * .6)
    return Profile(record, mode, rows, limits, bounds)
