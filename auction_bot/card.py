from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .chart import FONT_DIR, GOLD, PANEL, SCALE, WIDTH, render_chart
from .market import PERIODS, ItemHistory

BORDER = "#2c2c29"
DIVIDER = "#242422"
TEXT = "#f2f1ed"
SUBTLE = "#c9c8bf"
MUTED = "#8e8d85"
SILVER = "#c9ced6"
COPPER = "#e0915a"
UP = "#4fd17a"
DOWN = "#f27777"
TITLE_COLORS = {
    "POOR": "#9d9d9d",
    "UNCOMMON": "#3ad427",
    "RARE": "#3d8ff0",
    "EPIC": "#b26cf0",
    "LEGENDARY": "#ff8c1a",
}
ACTIVITY_COLORS = {"Active": UP, "Slow": GOLD, "Thin": "#e07a45"}

PAD = 14
HEADER = 60
STRIP = 28
CHART = 118
RADIUS = 10

Run = tuple[str, ImageFont.FreeTypeFont, str]


def money_parts(copper: int) -> list[tuple[str, str, str]]:
    gold, remainder = divmod(copper, 10_000)
    silver, copper = divmod(remainder, 100)
    parts = [(gold, "g", GOLD), (silver, "s", SILVER), (copper, "c", COPPER)]
    return [(f"{amount:,}", unit, color) for amount, unit, color in parts if amount] or [
        ("0", "c", COPPER)
    ]


def money_text(copper: int | None) -> str:
    if copper is None:
        return "—"
    return " ".join(amount + unit for amount, unit, _ in money_parts(copper))


def item_details(item: dict) -> str:
    details = list(dict.fromkeys(value for value in (item.get("sub"), item.get("cls")) if value))
    if item.get("lvl"):
        details.append(f"item level {item['lvl']}")
    return " · ".join(details)


def sales_lines(history: ItemHistory) -> tuple[str, str]:
    trading = history.trading
    if trading.sold_24h is None:
        sold = "24h sales not available"
    elif trading.sold_24h == 0:
        sold = "No sales seen in 24h"
    else:
        sold = f"{trading.sold_24h:,} sold in 24h (inferred)"
        if trading.average_paid is not None:
            sold += f" · avg {money_text(trading.average_paid)}"
    supply = (
        "Listings unavailable" if history.listed is None else f"{history.listed:,} units listed"
    )
    days = trading.days_of_supply
    if days is not None:
        supply += " (<1 day of supply)" if days < 1 else f" ({days:.1f} days of supply)"
    return sold, supply


def relative_change(before: float, after: int) -> float | None:
    return (after - before) / before * 100 if before else None


def percent_text(change: float) -> str:
    return f"{abs(change):,.1f}%" if abs(change) >= 0.1 else "<0.1%"


def trend_label(asks: list[int]) -> tuple[str, str]:
    if len(asks) < 2:
        return "—", MUTED
    before, after = asks[0], asks[-1]
    if before == after:
        return "0.0%", MUTED
    color, sign = (UP, "+") if after > before else (DOWN, "−")
    total = money_text(abs(after - before))
    change = relative_change(before, after)
    if change is None:
        return f"{sign}{total}", color
    return f"{sign}{total} ({sign}{percent_text(change)})", color


@dataclass(frozen=True)
class StackCost:
    quantity: int
    total: int | None
    note: str


@lru_cache(maxsize=32)
def font(size: float, *, bold: bool = False) -> ImageFont.FreeTypeFont:
    # Vercel's Python runtime does not provide Pillow's optional libraqm layout engine.
    return ImageFont.truetype(
        FONT_DIR / ("Inter-Bold.ttf" if bold else "Inter-Regular.ttf"),
        round(size * SCALE),
        layout_engine=ImageFont.Layout.BASIC,
    )


class Canvas:
    """Draws in logical pixels on an image rendered at SCALE."""

    def __init__(self, image: Image.Image):
        self.image = image
        self.draw = ImageDraw.Draw(image)

    def width(self, runs: list[Run]) -> float:
        return sum(self.draw.textlength(text, font=face) for text, face, _ in runs) / SCALE

    def text(self, x: float, baseline: float, runs: list[Run], *, anchor: str = "ls") -> float:
        """Draw runs on one baseline. anchor "rs" right-aligns them at x."""
        if anchor == "rs":
            x -= self.width(runs)
        for text, face, color in runs:
            self.draw.text((x * SCALE, baseline * SCALE), text, font=face, fill=color, anchor="ls")
            x += self.draw.textlength(text, font=face) / SCALE
        return x

    def fit(self, text: str, width: float, face: ImageFont.FreeTypeFont) -> str:
        limit = width * SCALE
        if self.draw.textlength(text, font=face) <= limit:
            return text
        while text and self.draw.textlength(text + "…", font=face) > limit:
            text = text[:-1]
        return text.rstrip(" ·") + "…"

    def line(self, y: float) -> None:
        self.draw.line(
            ((PAD * SCALE, y * SCALE), ((WIDTH - PAD) * SCALE, y * SCALE)),
            fill=DIVIDER,
            width=SCALE,
        )


def price_runs(
    copper: int | None, size: float, *, empty: str = "—", color: str | None = None
) -> list[Run]:
    if copper is None:
        return [(empty, font(size, bold=True), MUTED)]
    runs: list[Run] = []
    for amount, unit, coin in money_parts(copper):
        if runs:
            runs.append((" ", font(size * 0.6), coin))
        runs.append((amount, font(size, bold=True), color or coin))
        runs.append((unit, font(size * 0.78, bold=True), color or coin))
    return runs


def trend_runs(asks: list[int], hours: int) -> list[Run]:
    period = (f"  {PERIODS[hours]}", font(11.5), MUTED)
    if len(asks) < 2:
        return [("No trend yet", font(11.5), MUTED), period]
    before, after = asks[0], asks[-1]
    if before == after:
        return [("■ Unchanged", font(11.5, bold=True), MUTED), period]
    color, arrow, sign = (UP, "▲", "+") if after > before else (DOWN, "▼", "−")
    change = relative_change(before, after)
    runs: list[Run] = [(f"{arrow} ", font(9.5, bold=True), color)]
    if change is not None:
        runs.append((percent_text(change), font(11.5, bold=True), color))
        runs.append((f"  {sign}{money_text(abs(after - before))}", font(11.5), color))
    else:
        runs.append((f"{sign}{money_text(abs(after - before))}", font(11.5, bold=True), color))
    return [*runs, period]


def stat_runs(label: str, value: list[Run]) -> list[Run]:
    return [(label + "  ", font(11), MUTED), *value]


def number_runs(value: int | None) -> list[Run]:
    return [("—" if value is None else f"{value:,}", font(11.5, bold=True), SUBTLE)]


def paste_icon(canvas: Canvas, icon: bytes | None, quality_color: str) -> None:
    x, y, size = PAD, (HEADER - 38) / 2 + 1, 38
    box = tuple(round(v * SCALE) for v in (x, y, x + size, y + size))
    canvas.draw.rounded_rectangle(box, radius=6 * SCALE, fill="#232321", outline=BORDER)
    if not icon:
        return
    try:
        with Image.open(BytesIO(icon)) as source:
            inner = box[2] - box[0] - 2 * SCALE
            portrait = ImageOps.fit(source.convert("RGB"), (inner, inner), Image.Resampling.LANCZOS)
    except (OSError, Image.DecompressionBombError):
        return
    mask = Image.new("L", portrait.size)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, inner - 1, inner - 1), radius=5 * SCALE, fill=255)
    canvas.image.paste(portrait, (box[0] + SCALE, box[1] + SCALE), mask)
    canvas.draw.rounded_rectangle(
        box, radius=6 * SCALE, outline=quality_color, width=max(1, round(1.25 * SCALE))
    )


def render_price_card(
    history: ItemHistory,
    hours: int,
    points: list[tuple[int, int | None]],
    asks: list[int],
    icon: bytes | None,
    cost: StackCost | None,
    *,
    show_chart: bool,
) -> bytes:
    show_chart = show_chart and bool(asks)
    height = HEADER + (CHART if show_chart else 0) + STRIP + (STRIP if cost else 0) + 4
    image = Image.new("RGBA", (WIDTH * SCALE, height * SCALE), (0, 0, 0, 0))
    canvas = Canvas(image)
    canvas.draw.rounded_rectangle(
        (0, 0, WIDTH * SCALE - 1, height * SCALE - 1),
        radius=RADIUS * SCALE,
        fill=PANEL,
        outline=BORDER,
        width=SCALE,
    )

    item = history.item
    quality = TITLE_COLORS.get(item.get("q"), TEXT)
    paste_icon(canvas, icon, TITLE_COLORS.get(item.get("q"), BORDER))

    # Right: lowest ask and the period trend.
    right = WIDTH - PAD
    price = price_runs(history.ask, 21, empty="Not listed" if history.listed == 0 else "—")
    trend = trend_runs(asks, hours)
    canvas.text(right, 30, price, anchor="rs")
    canvas.text(right, 48, trend, anchor="rs")
    reserved = max(canvas.width(price), canvas.width(trend)) + 16

    # Left: item name, market activity and item type.
    left = PAD + 38 + 11
    name_face = font(16.5, bold=True)
    name = item.get("name") or f"Item #{item['id']}"
    canvas.text(
        left, 28, [(canvas.fit(name, right - reserved - left, name_face), name_face, quality)]
    )
    activity = history.trading.activity(history.listed, history.auctions)
    dot = ACTIVITY_COLORS.get(activity, MUTED)
    cx, cy = left + 3.5, 43.6
    canvas.draw.ellipse(tuple(round(v * SCALE) for v in (cx - 3, cy - 3, cx + 3, cy + 3)), fill=dot)
    after_badge = canvas.text(left + 11, 48, [(activity, font(11.5, bold=True), SUBTLE)])
    details = item_details(item).replace("item level", "ilvl")
    if details:
        face = font(11.5)
        room = right - reserved - after_badge - 2
        canvas.text(after_badge, 48, [(canvas.fit("  ·  " + details, room, face), face, MUTED)])

    y = HEADER
    if show_chart:
        chart = render_chart(points, history.snapshot, hours, CHART, listed=history.ask is not None)
        image.paste(chart, (0, y * SCALE))
        # Re-draw the panel edge the chart covered.
        canvas.draw.line(((0, y * SCALE), (0, (y + CHART) * SCALE)), fill=BORDER, width=SCALE)
        canvas.draw.line(
            ((WIDTH * SCALE - SCALE, y * SCALE), (WIDTH * SCALE - SCALE, (y + CHART) * SCALE)),
            fill=BORDER,
            width=SCALE,
        )
        y += CHART
    canvas.line(y)

    # Quote strip: next ask, vendor price, supply and inferred sales.
    gap = (
        relative_change(history.ask, history.next_ask)
        if history.ask and history.next_ask is not None
        else None
    )
    next_ask = price_runs(history.next_ask, 11.5)
    if gap is not None and gap >= 0.1:
        next_ask.append((f"  +{percent_text(gap)}", font(11), MUTED))
    cells = [
        stat_runs("Next", next_ask),
        stat_runs("Vendor", price_runs(item.get("sell") or None, 11.5)),
        stat_runs("Listed", number_runs(history.listed)),
        stat_runs("Sold 24h", number_runs(history.trading.sold_24h)),
    ]
    baseline = y + 18
    widths = [canvas.width(cell) for cell in cells]
    spacing = (WIDTH - 2 * PAD - sum(widths)) / (len(cells) - 1)
    if spacing < 10:
        cells.pop()
        widths.pop()
        spacing = (WIDTH - 2 * PAD - sum(widths)) / (len(cells) - 1)
    x = PAD
    for cell, width in zip(cells, widths, strict=True):
        canvas.text(x, baseline, cell)
        x += width + spacing

    if cost:
        y += STRIP
        canvas.line(y)
        label = [(f"Buy {cost.quantity:,}", font(11), MUTED), ("  ", font(11), MUTED)]
        if cost.total is None:
            value = [(cost.note, font(11.5), SUBTLE)]
        else:
            value = [*price_runs(cost.total, 11.5), (f"  {cost.note}", font(11), MUTED)]
        canvas.text(PAD, y + 18, [*label, *value])

    with BytesIO() as output:
        image.save(output, format="PNG", optimize=True)
        return output.getvalue()
