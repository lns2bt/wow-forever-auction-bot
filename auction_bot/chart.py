from datetime import UTC, datetime
from io import BytesIO
from math import nan
from threading import Lock

from .market import HOUR_MS, PERIODS

BACKGROUND = "#171b23"
LABEL = "#b6c0d0"
GOLD = "#fac660"
_render_lock = Lock()


def render_chart(points: list[tuple[int, int | None]], snapshot: int, hours: int) -> bytes:
    # Matplotlib shares font state. Import and render off the HTTP event loop.
    with _render_lock:
        return _render_chart(points, snapshot, hours)


def _render_chart(points: list[tuple[int, int | None]], snapshot: int, hours: int) -> bytes:
    from matplotlib import dates, ticker
    from matplotlib.figure import Figure

    highest = max(ask for _, ask in points if ask is not None)
    if highest >= 10_000:
        scale, unit = 10_000, "gold"
    elif highest >= 100:
        scale, unit = 100, "silver"
    else:
        scale, unit = 1, "copper"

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

    figure = Figure(figsize=(6.1, 1.95), dpi=120, facecolor=BACKGROUND)
    axis = figure.add_subplot(facecolor=BACKGROUND)
    axis.plot(times, prices, color=GOLD, linewidth=1.5, marker=".", markersize=2.8)
    axis.set_xlim(
        datetime.fromtimestamp((snapshot - hours * HOUR_MS) / 1000, UTC),
        datetime.fromtimestamp(snapshot / 1000, UTC),
    )
    axis.set_ylim(bottom=max(axis.get_ylim()[0], 0))
    axis.set_title(
        f"Lowest ask per unit  /  {PERIODS[hours]}  /  {unit}  /  UTC",
        loc="left",
        color=LABEL,
        fontsize=9,
        pad=10,
    )
    axis.yaxis.set_major_locator(ticker.MaxNLocator(nbins=4, integer=scale == 1))
    axis.ticklabel_format(axis="y", useOffset=False, style="plain")
    if hours == 24:
        axis.xaxis.set_major_locator(dates.HourLocator(interval=6, tz=UTC))
        axis.xaxis.set_major_formatter(dates.DateFormatter("%H:%M", tz=UTC))
    else:
        axis.xaxis.set_major_locator(dates.DayLocator(interval=max(1, hours // 144), tz=UTC))
        axis.xaxis.set_major_formatter(dates.DateFormatter("%d %b", tz=UTC))
    axis.grid(axis="y", color="#303847", linewidth=0.7)
    axis.tick_params(axis="both", colors=LABEL, labelsize=8, length=0, pad=5)
    for spine in axis.spines.values():
        spine.set_visible(False)

    figure.tight_layout(pad=1.1)
    with BytesIO() as image:
        figure.savefig(image, format="png")
        return image.getvalue()
