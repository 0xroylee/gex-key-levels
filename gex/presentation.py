"""GEX board projection, charts and broadcast text."""

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from io import BytesIO
from typing import TypedDict
import math

from . import model as g
from .i18n import Message, Translator
from .providers import PROVIDER_LABELS

from .theme import DARK

UP = "#63cb9c"
DOWN = "#ff8192"
INK = "#f1f3f5"
MUTED = "#a6acb4"
PANEL = "#15171a"


class Aggregate(g.Scope):
    captured: str
    expires_at: datetime
    loaded: int
    total: int


class BoardCard(TypedDict):
    symbol: str
    spot: float
    kind: str
    change_pct: float | None
    provider: str
    source: str
    session: str
    captured: str
    quote_at: str | None
    front: g.Scope
    all: Aggregate | None
    view: float
    near: float
    warnings: tuple[Message, ...]


def previous_aggregate(card: BoardCard, previous: BoardCard | None) -> Aggregate | None:
    if (previous and card["front"]["expiry"] is not None
            and previous["front"]["expiry"] == card["front"]["expiry"]
            and all(card[key] == previous[key] for key in ("session", "provider", "symbol"))):
        return previous["all"]
    return None


def board_data(snapshot: g.ChainSnapshot, analysis: dict, full=False, previous=None) -> BoardCard:
    day = snapshot.captured.astimezone(g.NY).date()
    expiry = snapshot.expirations[0] if snapshot.expirations else None
    if expiry is None:
        front: g.Scope = {"title_key": "chart.near", "expiry": None, "levels": [], "valid": 0, "expected": 0,
                 "put_call": {"oi": None, "volume": None}}
    else:
        title = "chart.0dte" if expiry == day else "chart.nearest"
        front = g.scope(snapshot, title, expiry)
    if full:
        label = "chart.all" if snapshot.loaded == snapshot.expirations else "chart.loaded"
        midnight = datetime.combine(day + timedelta(days=1), time(), g.NY)
        whole: Aggregate | None = {
            **g.scope(snapshot, label), "captured": snapshot.captured.isoformat(),
            "expires_at": min(g.expiry_close(expiry), midnight) if expiry else midnight,
            "loaded": len(snapshot.loaded), "total": len(snapshot.expirations),
        }
    else:
        whole = None
    card: BoardCard = {"symbol": snapshot.symbol, "spot": snapshot.spot, "kind": snapshot.quote_label,
            "change_pct": snapshot.change_pct,
            "provider": snapshot.provider, "source": PROVIDER_LABELS.get(snapshot.provider, snapshot.provider),
            "session": day.isoformat(), "captured": snapshot.captured.isoformat(),
            "quote_at": snapshot.quote_at.isoformat() if snapshot.quote_at else None,
            "front": front, "all": whole, "view": analysis["view_pct"] / 100,
            "near": analysis["near_pct"] / 100, "warnings": snapshot.warnings}
    if not full and previous:
        card["all"] = previous_aggregate(card, previous)
    return card


def near_levels(levels, spot, near):
    positive = [(k, v) for k, v in levels if spot <= k <= spot * (1 + near) and v > g.ZERO]
    negative = [(k, v) for k, v in levels if spot * (1 - near) <= k <= spot and v < -g.ZERO]
    return (sorted(positive, key=lambda item: (-item[1], item[0]))[:2],
            sorted(negative, key=lambda item: (item[1], -item[0]))[:2])


def far_walls(levels, spot, near):
    far_positive = [(k, v) for k, v in levels if k > spot * (1 + near) and v > g.ZERO]
    far_negative = [(k, v) for k, v in levels if k < spot * (1 - near) and v < -g.ZERO]
    return (max(far_positive, key=lambda item: item[1], default=None),
            min(far_negative, key=lambda item: item[1], default=None))


def display_level(k):
    return f"{k:,.2f}".rstrip("0").rstrip(".")


def display_price(price):
    return f"{price:,.2f}"


def level_text(item):
    k, value = item
    return f"{display_level(k)} ({value:+,.1f}M)"


def scope_title(scope, translate):
    key = scope["title_key"]
    if key == "chart.nearest":
        return translate(key, date=f"{scope['expiry']:%m-%d}")
    if key == "chart.loaded":
        return translate(key, loaded=scope["loaded"], total=scope["total"])
    return translate(key)


def read_view(card, colors=DARK):
    spot, front = card["spot"], card["front"]
    levels = dict(front["levels"])
    flip = g.flip_nearby(levels, spot)
    if flip:
        side = flip_side(spot, flip)
        direction = {"above": 1, "below": -1, "at": 0}[side]
    else:
        total = math.fsum(levels.values())
        direction = 1 if total > g.ZERO else -1 if total < -g.ZERO else 0
    if not levels:
        state, color = "state.unconfirmed", colors.muted
    elif direction > 0:
        state, color = "state.positive", colors.up_text
    elif direction < 0:
        state, color = "state.negative", colors.down_text
    else:
        state, color = "state.neutral", colors.muted
    return flip, state, color, *near_levels(front["levels"], spot, card["near"])


def flip_side(spot, flip):
    if spot == flip.estimate:
        return "at"
    return "above" if spot > flip.estimate else "below"


def trader_summary(card, mode="overview", translate=None):
    t = translate or Translator()
    spot = card["spot"]
    flip, state, _, positive, negative = read_view(card)
    fields = {"quote": t(card["kind"]), "price": display_price(spot), "state": t(state)}
    if flip:
        first = t(f"summary.{flip_side(spot, flip)}", flip=display_price(flip.estimate), **fields)
    else:
        first = t("summary.no_flip" if card["front"]["levels"] else "summary.wait", **fields)
    conditions = []
    if positive:
        up = [display_level(point[0]) for point in sorted(positive)]
        conditions.append(t("summary.up_pair", level=up[0], next=up[1]) if len(up) == 2
                          else t("summary.up_one", level=up[0]))
    if negative and mode == "overview":
        down = [display_level(point[0]) for point in sorted(negative, reverse=True)]
        conditions.append(t("summary.down_pair", level=down[0], next=down[1]) if len(down) == 2
                          else t("summary.down_one", level=down[0]))
    if len(conditions) == 2:
        second = t("summary.both", up=conditions[0], down=conditions[1])
    elif conditions:
        second = t("summary.one", condition=conditions[0])
    else:
        second = t("summary.none_long" if mode == "long" else "summary.none", percent=f"{card['near']:.0%}")
    return first, second


def distance_pct(spot, flip):
    return (spot / flip.estimate - 1) * 100 if flip and flip.estimate > 0 else None


def clipboard_report(card, mode="overview", translate=None, *, crowding=None):
    t = translate or Translator()
    flip, state, _, positive, negative = read_view(card)
    distance = distance_pct(card["spot"], flip)
    if distance is None:
        flip_text = t("level.no_flip")
    else:
        flip_text = f"{display_price(flip.estimate)} · {t('level.distance', distance=f'{distance:+.2f}%')}"
    lines = [
        t("copy.header", symbol=card["symbol"], expiry=scope_title(card["front"], t),
          quote=t(card["kind"]), price=display_price(card["spot"]), source=t(card["source"])),
        f"Flip {flip_text} · {t(state)}",
        f"{t('level.positive')}  " + (" / ".join(map(level_text, positive)) or t("copy.none")),
    ]
    if mode == "overview":
        lines.append(f"{t('level.negative')}  " + (" / ".join(map(level_text, negative)) or t("copy.none")))
    lines.extend(trader_summary(card, mode, t))
    if crowding is not None:
        pieces = []
        volume = crowding["volume"]
        if volume.get("average") is not None:
            pieces.append(t("crowd.copy_short", etf=crowding["equity"], date=volume["date"],
                            value=f'{volume["average"]:.1f}%'))
        ratio = (card["front"].get("put_call") or {}).get("oi")
        if ratio is not None:
            pieces.append(t("crowd.copy_pc", value=f"{ratio:.2f}"))
        cot = crowding["cot"]
        rank = cot.get("leveraged", {}).get("percentile")
        if rank is not None:
            pieces.append(t("crowd.copy_cot", future=crowding["future"], date=cot["date"], value=f"{rank:.1f}%"))
        if pieces:
            lines.append(t("crowd.copy", values=" · ".join(pieces)))
    return "\n".join(lines)


def axis_bounds(card):
    spot = card["spot"]
    low, high = spot * (1 - card["view"]), spot * (1 + card["view"])
    for panel in (card["front"], card.get("all")):
        if not panel:
            continue
        up, down = near_levels(panel["levels"], spot, card["near"])
        for strike, _ in (*up, *down):
            padding = spot * .003
            low, high = min(low, strike - padding), max(high, strike + padding)
    return low, high


def label_heights(points, low, high, reference_lines):
    span = high - low
    lower, upper = low + span * .025, high - span * .025
    blocked = [(line, span * .029) for line in reference_lines if low <= line <= high]
    label_gap = span * .052
    epsilon = span * 1e-9
    for point in sorted(points, key=lambda item: (-abs(item[1]), item[0])):
        strike, _ = point
        edges = [edge for center, radius in blocked for edge in (center - radius, center + radius)]
        candidates = [min(upper, max(lower, strike)), lower, upper, *edges]
        safe = [y for y in candidates if lower <= y <= upper
                and all(abs(y - center) >= radius - epsilon for center, radius in blocked)]
        if safe:
            y = min(safe, key=lambda candidate: abs(candidate - strike))
            blocked.append((y, label_gap))
            yield point, y


@dataclass(frozen=True, slots=True)
class ChartGeometry:
    low: float
    high: float
    xmin: float
    xmax: float
    spot: float
    flip: float | None
    bars: list[tuple[float, float, float]]
    labels: list[tuple[tuple[float, float], float]]


def chart_geometry(card: BoardCard, panel: g.Scope) -> ChartGeometry:
    """Shared data coordinates for native drawing and high-resolution export."""
    return level_geometry(panel["levels"], card["spot"], card["near"], axis_bounds(card))


def level_geometry(levels, spot, near, limits) -> ChartGeometry:
    low, high = limits
    visible = [(k, v) for k, v in levels if low <= k <= high and abs(v) > g.ZERO]
    bars = []
    for i, (strike, value) in enumerate(visible):
        height = (high - low) * .014
        for j in (i - 1, i + 1):
            if 0 <= j < len(visible):
                height = min(height, abs(strike - visible[j][0]) * .72)
        bars.append((strike, value, height))
    values = [0.0] + [v for _, v in visible]
    vmin, vmax = min(values), max(values)
    padding = (vmax - vmin or 1) * .60
    crossing = g.flip_nearby(dict(levels), spot)
    flip = crossing.estimate if crossing and low <= crossing.estimate <= high else None
    references = [spot] if flip is None else [spot, flip]
    labels = []
    for sign, points in zip((1, -1), near_levels(visible, spot, near)):
        peak = max((pair for pair in visible if sign * pair[1] > 0),
                   key=lambda pair: abs(pair[1]), default=None)
        if peak and peak not in points:
            points = [*points, peak]
        labels.extend(label_heights(points, low, high, references))
    return ChartGeometry(low, high, vmin - padding, vmax + padding, spot, flip, bars, labels)


def dashboard_chart(card, colors=DARK, dpi=145):
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from matplotlib.ticker import FuncFormatter, MaxNLocator
    from PIL import Image

    fig = Figure(figsize=(11.2, 4.05), dpi=dpi, facecolor=colors.panel)
    FigureCanvasAgg(fig)
    panels = [card["front"]]
    if card.get("all"):
        panels.append(card["all"])
    axes = fig.subplots(1, len(panels), sharey=True, squeeze=False)[0]
    for ax, panel in zip(axes, panels):
        plot = chart_geometry(card, panel)
        ax.set_facecolor(colors.panel)
        ax.set_ylim(plot.low, plot.high)
        ax.axvline(0, color=colors.border, linewidth=.75)
        ax.yaxis.set_major_locator(MaxNLocator(7))
        ax.yaxis.set_major_formatter(FuncFormatter(lambda x, _: display_level(x)))
        ax.xaxis.set_major_locator(MaxNLocator(5))
        ax.xaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{x:,.0f}M" if x else "0"))
        ax.tick_params(colors=colors.muted, labelsize=8, length=0, pad=6)
        ax.grid(axis="x", color=colors.grid, alpha=.9, linewidth=.75, zorder=0)
        for spine in ax.spines.values():
            spine.set_visible(False)
        ax.axhline(plot.spot, color=colors.blue, linestyle="--", linewidth=1.0, zorder=4)
        if not panel or not panel["levels"]:
            ax.set_xticks([])
            ax.set_axisbelow(True)
            continue
        if plot.bars:
            xs, vals, heights = zip(*plot.bars)
            ax.barh(xs, vals, height=heights, color=[colors.up if v > 0 else colors.down for v in vals], zorder=2)
            ax.set_xlim(plot.xmin, plot.xmax)
        if plot.flip is not None:
            ax.axhline(plot.flip, color=colors.gold, linestyle=":", linewidth=1.2, zorder=4)
        for (strike, value), y in plot.labels:
            ax.annotate(level_text((strike, value)), (value, strike), xytext=(value, y),
                        textcoords="data", ha="left" if value > 0 else "right", va="center",
                        color=colors.up_text if value > 0 else colors.down_text, fontsize=9, zorder=5,
                        bbox={"facecolor": colors.label_bg, "alpha": .85, "edgecolor": "none", "pad": 1.8},
                        arrowprops={"arrowstyle": "-", "color": colors.muted, "lw": .55, "shrinkA": 0})
    fig.subplots_adjust(left=.092, right=.987, bottom=.09, top=.975, wspace=.23)
    memory = BytesIO()
    fig.savefig(memory, format="png", facecolor=colors.panel)
    memory.seek(0)
    with Image.open(memory) as image:
        return image.copy()
