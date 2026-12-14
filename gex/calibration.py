"""Per-symbol, per-event walk-forward evaluation with equal session weights."""
from __future__ import annotations

from collections import defaultdict
from statistics import mean

from .history import History, MODES, Outcome, Score, outcome
from .probability import chance, events, law, signal

COEFFICIENTS = (0., -.3, -.15, .15, .3)
TRAIN = 15
TEST = 20


def observed(mode: str, lo: float, hi: float, spot: float, result: Outcome):
    if mode == "close":
        return None if result.close is None else lo <= result.close < hi
    if result.high is None or result.low is None:
        return None
    if mode == "range":
        return result.low > lo and result.high < hi
    return result.high >= lo if lo > spot else result.low <= lo


def daily_score(obs, result: Outcome, mode: str):
    grid = events(obs, mode)
    truth = [observed(mode, a, b, obs.spot, result) for a, b in grid]
    if any(v is None for v in truth):
        return None
    scores = {}
    for coefficient in COEFFICIENTS:
        model = law(obs, coefficient)
        predictions = [chance(model, mode, a, b) for a, b in grid]
        errors = [(p, int(bool(v))) for p, v in zip(predictions, truth)]
        scores[coefficient] = errors
    return scores


def brier(rows):
    return mean((p-y)**2 for p, y in rows)


def calibration(rows):
    buckets = defaultdict(list)
    for p, actual in rows:
        buckets[min(4, int(p*5))].append(p-actual)
    return sum(abs(sum(residuals)) for residuals in buckets.values()) / len(rows)


def evaluate(days) -> Score:
    """Select using earlier sessions only. An unhelpful fit defaults to the IV model."""
    if len(days) <= TRAIN:
        return Score(len(days))
    losses = [{k: brier(samples) for k, samples in day.items()} for day in days]

    def fit(stop):
        training = losses[max(0, stop-40):stop]
        return min(COEFFICIENTS, key=lambda k: sum(row[k] for row in training))

    baseline, candidate = [], []
    tested = range(max(TRAIN, len(days)-40), len(days))
    for i in tested:
        baseline.extend(days[i][0.])
        candidate.extend(days[i][fit(i)])
    base, score, error = brier(baseline), brier(candidate), calibration(candidate)
    coefficient = fit(len(days))
    valid = (len(tested) >= TEST and coefficient != 0 and score < base * .98 and
             error <= .10 and error <= calibration(baseline) + .01)
    return Score(len(days), len(tested), base, score, error, coefficient if valid else None)


def validate(store: History, symbol: str, before: str) -> dict[str, Score]:
    # One forecast nearest the middle of each session. Selection uses time only.
    data = {key: [] for key in MODES}
    for day in reversed(store.days(symbol, before)):
        obs = store.representative(symbol, day)
        if not obs or signal(obs) is None:
            continue
        result = outcome(obs, store.bars(obs))
        for mode in MODES:
            samples = daily_score(obs, result, mode)
            if samples:
                data[mode].append(samples)
    return {key: evaluate(days) for key, days in data.items()}
