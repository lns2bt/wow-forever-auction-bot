from datetime import UTC, datetime
from io import BytesIO
from math import nan
from pathlib import Path
from threading import Lock

from PIL import Image

from .market import HOUR_MS, PERIODS

WIDTH = 820
HEIGHT = 276
FONT_DIR = Path(__file__).with_name("fonts")
BACKGROUND = "#171716"
LABEL = "#c3c2b7"
GOLD = "#e8bd55"
_render_lock = Lock()


def render_chart(points: list[tuple[int, int | None]], snapshot: int, hours: int) -> Image.Image:
    # Matplotlib shares font state. Import and render off the HTTP event loop.
    with _render_lock:
        return _render_chart(points, snapshot, hours)


def _render_chart(points: list[tuple[int, int | None]], snapshot: int, hours: int) -> Image.Image:
    from matplotlib import dates, ticker
    from matplotlib.figure import Figure
    from matplotlib.font_manager import FontProperties

    highest = max(ask for _, ask in points if ask is not None)
    if highest >= 10_000:
        scale, unit = 10_000, "g"
    else:
        scale, unit = 100, "s"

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

    figure = Figure(figsize=(WIDTH / 100, HEIGHT / 100), dpi=100, facecolor=BACKGROUND)
    axis = figure.add_subplot(facecolor=BACKGROUND)
    axis.step(times, prices, where="post", color=GOLD, linewidth=1.55)
    # Keep individual observations visible for sparse histories.
    axis.plot(times, prices, linestyle="none", color=GOLD, marker=".", markersize=2)
    axis.set_xlim(
        datetime.fromtimestamp((snapshot - hours * HOUR_MS) / 1000, UTC),
        datetime.fromtimestamp(snapshot / 1000, UTC),
    )
    axis.set_ylim(bottom=max(axis.get_ylim()[0], 0))
    axis.set_title(
        f"Lowest ask · {PERIODS[hours]} · UTC",
        loc="left",
        color=LABEL,
        fontproperties=FontProperties(fname=FONT_DIR / "Inter-Bold.ttf", size=13),
        pad=10,
    )
    axis.yaxis.tick_right()
    axis.yaxis.set_major_locator(ticker.MaxNLocator(nbins=4))
    axis.yaxis.set_major_formatter(
        ticker.FuncFormatter(lambda price, _: f"{price:,.2f}".rstrip("0").rstrip(".") + unit)
    )
    if hours == 24:
        axis.xaxis.set_major_locator(dates.HourLocator(interval=6, tz=UTC))
        axis.xaxis.set_major_formatter(dates.DateFormatter("%H:%M", tz=UTC))
    else:
        axis.xaxis.set_major_locator(dates.DayLocator(interval=max(1, hours // 144), tz=UTC))
        axis.xaxis.set_major_formatter(dates.DateFormatter("%d %b", tz=UTC))
    axis.grid(color="#282825", linewidth=0.8)
    axis.tick_params(axis="both", colors=LABEL, length=0, pad=6)
    regular = FontProperties(fname=FONT_DIR / "Inter-Regular.ttf", size=12)
    for label in [*axis.get_xticklabels(), *axis.get_yticklabels()]:
        label.set_fontproperties(regular)
    for side, spine in axis.spines.items():
        spine.set_visible(side in ("right", "bottom"))
        spine.set_color("#5a5953")

    figure.tight_layout(pad=1.1)
    with BytesIO() as image:
        figure.savefig(image, format="png")
        image.seek(0)
        with Image.open(image) as chart:
            return chart.convert("RGB")
