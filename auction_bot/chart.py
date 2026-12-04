from datetime import UTC, datetime
from io import BytesIO
from math import isnan, nan
from pathlib import Path
from threading import Lock

from PIL import Image

from .market import HOUR_MS

FONT_DIR = Path(__file__).with_name("fonts")
# Cards are laid out in logical pixels for Discord's ~520 px embed width and
# rendered at SCALE so text stays sharp on high-density screens.
WIDTH = 520
SCALE = 2
PANEL = "#161615"
GRID = "#252523"
AXIS_LABEL = "#8e8d85"
GOLD = "#ffd35c"
INK = "#1a1408"
_render_lock = Lock()


def price_scale(highest: int) -> tuple[int, str]:
    if highest >= 10_000:
        return 10_000, "g"
    if highest >= 100:
        return 100, "s"
    return 1, "c"


def axis_price(value: float, unit: str) -> str:
    digits = 0 if unit == "c" or abs(value) >= 100 else 1 if abs(value) >= 10 else 2
    text = f"{value:,.{digits}f}"
    if digits:
        text = text.rstrip("0").rstrip(".")
    return text + unit


def render_chart(
    points: list[tuple[int, int | None]],
    snapshot: int,
    hours: int,
    height: int,
    *,
    listed: bool = True,
) -> Image.Image:
    """Render the lowest-ask line. Only tag the last ask while the item is still listed."""
    # Matplotlib shares font state. Import and render off the HTTP event loop.
    with _render_lock:
        return _render_chart(points, snapshot, hours, height, listed)


def _render_chart(
    points: list[tuple[int, int | None]], snapshot: int, hours: int, height: int, listed: bool
) -> Image.Image:
    import numpy as np
    from matplotlib import dates, ticker
    from matplotlib.figure import Figure
    from matplotlib.font_manager import FontProperties
    from matplotlib.path import Path as MplPath

    asks = [ask for _, ask in points if ask is not None]
    scale, unit = price_scale(max(asks))

    times, prices = [], []
    previous = None
    for timestamp, ask in points:
        time = datetime.fromtimestamp(timestamp / 1000, UTC)
        if previous is not None and timestamp - previous > 1.5 * HOUR_MS:
            times.append(time)
            prices.append(nan)
        times.append(time)
        prices.append(ask / scale if ask is not None else nan)
        previous = timestamp
    last = asks[-1] / scale

    # With dpi = 72 × SCALE, point sizes equal logical pixels.
    dpi = 72 * SCALE
    figure = Figure(figsize=(WIDTH * SCALE / dpi, height * SCALE / dpi), dpi=dpi)
    figure.patch.set_facecolor(PANEL)
    left, right, top, bottom = 14, 52, 6, 20
    axis = figure.add_axes(
        (
            left / WIDTH,
            bottom / height,
            (WIDTH - left - right) / WIDTH,
            (height - top - bottom) / height,
        ),
        facecolor=PANEL,
    )

    low, high = min(asks) / scale, max(asks) / scale
    pad = (high - low) * 0.14 or max(high * 0.05, 1 / scale)
    y_low, y_high = max(low - pad, 0), high + pad
    start = datetime.fromtimestamp((snapshot - hours * HOUR_MS) / 1000, UTC)
    end = datetime.fromtimestamp(snapshot / 1000, UTC)
    axis.set_xlim(start, end)
    axis.set_ylim(y_low, y_high)

    # Gold area under the line, fading towards the baseline.
    fill = axis.fill_between(times, prices, y_low, facecolor="none", linewidth=0)
    paths = fill.get_paths()
    if paths:
        gradient = np.zeros((256, 1, 4))
        gradient[:, 0, :3] = (1.0, 0.827, 0.361)
        gradient[:, 0, 3] = np.linspace(0.36, 0.0, 256) ** 1.3
        image = axis.imshow(
            gradient,
            aspect="auto",
            extent=(dates.date2num(start), dates.date2num(end), y_low, high),
            origin="upper",
            zorder=1,
        )
        image.set_clip_path(MplPath.make_compound_path(*paths), transform=axis.transData)

    sparse = sum(not isnan(price) for price in prices) < 24
    axis.plot(
        times,
        prices,
        color=GOLD,
        linewidth=1.5,
        solid_joinstyle="round",
        solid_capstyle="round",
        marker="o" if sparse else None,
        markersize=2.2,
        zorder=3,
    )
    bold = FontProperties(fname=FONT_DIR / "Inter-Bold.ttf", size=10)
    regular = FontProperties(fname=FONT_DIR / "Inter-Regular.ttf", size=10)
    if listed:
        axis.axhline(last, color=GOLD, linewidth=0.7, alpha=0.45, dashes=(2, 2.5), zorder=2)
        last_time = next(times[i] for i in range(len(prices) - 1, -1, -1) if not isnan(prices[i]))
        axis.scatter([last_time], [last], s=60, color=GOLD, alpha=0.18, linewidths=0, zorder=4)
        axis.scatter([last_time], [last], s=11, color=GOLD, linewidths=0, zorder=5)
        axis.annotate(
            axis_price(last, unit),
            xy=(1, last),
            xycoords=("axes fraction", "data"),
            xytext=(7, 0),
            textcoords="offset points",
            va="center",
            ha="left",
            color=INK,
            fontproperties=bold,
            bbox={"boxstyle": "round,pad=0.28,rounding_size=0.45", "fc": GOLD, "ec": "none"},
            annotation_clip=False,
            zorder=6,
        )

    # Leave room for the price tag by dropping axis labels it would cover.
    locator = ticker.MaxNLocator(nbins=4, integer=scale == 1)
    plot_height = height - top - bottom
    clearance = (y_high - y_low) * 15 / plot_height
    axis.set_yticks(
        [
            tick
            for tick in locator.tick_values(y_low, y_high)
            if y_low <= tick <= y_high and (not listed or abs(tick - last) > clearance)
        ]
    )
    axis.yaxis.tick_right()
    axis.yaxis.set_major_formatter(ticker.FuncFormatter(lambda value, _: axis_price(value, unit)))

    if hours == 24:
        x_locator = dates.HourLocator(byhour=range(0, 24, 6), tz=UTC)
        axis.xaxis.set_major_formatter(dates.DateFormatter("%H:%M", tz=UTC))
    else:
        interval = {168: 1, 336: 2, 720: 5}.get(hours, max(1, hours // 144))
        x_locator = dates.DayLocator(interval=interval, tz=UTC)
        axis.xaxis.set_major_formatter(dates.DateFormatter("%-d %b", tz=UTC))
    # Skip labels that would be cut off at the chart's left edge.
    first, final = dates.date2num(start), dates.date2num(end)
    margin = (final - first) * 18 / (WIDTH - left - right)
    axis.set_xticks(
        [tick for tick in x_locator.tick_values(start, end) if first + margin <= tick <= final]
    )

    axis.grid(axis="y", color=GRID, linewidth=0.7)
    axis.grid(axis="x", visible=False)
    axis.set_axisbelow(True)
    axis.tick_params(axis="both", colors=AXIS_LABEL, length=0, pad=5)
    for label in [*axis.get_xticklabels(), *axis.get_yticklabels()]:
        label.set_fontproperties(regular)
    for spine in axis.spines.values():
        spine.set_visible(False)

    with BytesIO() as output:
        figure.savefig(output, format="png", facecolor=PANEL)
        output.seek(0)
        with Image.open(output) as chart:
            return chart.convert("RGB")
