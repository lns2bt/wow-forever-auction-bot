from functools import lru_cache
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .chart import FONT_DIR, GOLD, WIDTH, render_chart
from .market import PERIODS, ItemHistory

SURFACE = "#171716"
BORDER = "#2a2a27"
TEXT = "#f0efec"
SUBTLE = "#c3c2b7"
MUTED = "#a09f95"
SILVER = "#c0c4ca"
COPPER = "#d08a52"
UP = "#4cc26a"
DOWN = "#ef7a7a"
TITLE_COLORS = {
    "POOR": "#9d9d9d",
    "UNCOMMON": "#3ad427",
    "RARE": "#3d8ff0",
    "EPIC": "#b26cf0",
    "LEGENDARY": "#ff8c1a",
}
ACTIVITY_COLORS = {"Active": UP, "Slow": GOLD, "Thin": "#e07a45"}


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
    percent = f"{abs(change):,.1f}%" if abs(change) >= 0.1 else "<0.1%"
    return f"{sign}{total} ({sign}{percent})", color


@lru_cache(maxsize=24)
def font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont:
    # Vercel's Python runtime does not provide Pillow's optional libraqm layout engine.
    return ImageFont.truetype(
        FONT_DIR / ("Inter-Bold.ttf" if bold else "Inter-Regular.ttf"),
        size,
        layout_engine=ImageFont.Layout.BASIC,
    )


def fit(draw: ImageDraw.ImageDraw, text: str, width: int, face: ImageFont.FreeTypeFont) -> str:
    if draw.textlength(text, font=face) <= width:
        return text
    while text and draw.textlength(text + "…", font=face) > width:
        text = text[:-1]
    return text.rstrip() + "…"


def draw_right(
    draw: ImageDraw.ImageDraw, y: int, runs: list[tuple[str, ImageFont.FreeTypeFont, str]]
) -> float:
    right = WIDTH - 20
    width = sum(draw.textlength(text, font=face) for text, face, _ in runs)
    if width > 385:
        runs = [
            (text, face.font_variant(size=max(10, int(face.size * 385 / width))), color)
            for text, face, color in runs
        ]
    for text, face, color in reversed(runs):
        draw.text((right, y), text, font=face, fill=color, anchor="rs")
        right -= draw.textlength(text, font=face)
    return right


def price_runs(
    copper: int | None, size: int, *, empty: str = "—"
) -> list[tuple[str, ImageFont.FreeTypeFont, str]]:
    if copper is None:
        return [(empty, font(size, bold=True), MUTED)]
    runs = []
    for amount, unit, color in money_parts(copper):
        if runs:
            runs.append((" ", font(size // 2), color))
        runs.extend(
            [
                (amount, font(size, bold=True), color),
                (unit, font(round(size * 0.8), bold=True), color),
            ]
        )
    return runs


def render_price_card(
    history: ItemHistory,
    hours: int,
    points: list[tuple[int, int | None]],
    asks: list[int],
    icon: bytes | None,
    estimate: str | None,
    *,
    show_chart: bool,
) -> bytes:
    header_height = 142 + (37 if estimate else 0)
    chart = render_chart(points, history.snapshot, hours) if show_chart and asks else None
    image = Image.new("RGB", (WIDTH, header_height + (chart.height + 8 if chart else 0)), "#0e0e0d")
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle(
        (0, 0, WIDTH - 1, header_height - 1), radius=13, fill=SURFACE, outline=BORDER
    )
    draw.rounded_rectangle((17, 47, 77, 107), radius=9, fill="#21211f", outline=BORDER)
    if icon:
        try:
            with Image.open(BytesIO(icon)) as source:
                portrait = ImageOps.fit(source.convert("RGB"), (58, 58))
        except (OSError, Image.DecompressionBombError):
            pass
        else:
            mask = Image.new("L", portrait.size)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, 57, 57), radius=8, fill=255)
            image.paste(portrait, (18, 48), mask)

    item = history.item
    label_left = draw_right(draw, 31, [("LOWEST ASK", font(15, bold=True), MUTED)])
    price_left = draw_right(
        draw, 70, price_runs(history.ask, 34, empty="Not listed" if history.listed == 0 else "—")
    )
    trend, color = trend_label(asks)
    trend_left = draw_right(
        draw,
        97,
        [(trend, font(17, bold=True), color), (f"  lowest ask, {PERIODS[hours]}", font(16), MUTED)],
    )

    gap = (
        relative_change(history.ask, history.next_ask)
        if history.ask and history.next_ask is not None
        else None
    )
    quote_left = draw_right(
        draw,
        121,
        [
            ("Next ask  ", font(16), SUBTLE),
            *price_runs(history.next_ask, 17),
            ("    Gap  ", font(16), SUBTLE),
            (f"{gap:,.1f}%" if gap is not None else "—", font(17, bold=True), TEXT),
            ("    Vendor bid  ", font(16), SUBTLE),
            *price_runs(item.get("sell") or None, 17),
        ],
    )

    name = item.get("name") or f"Item #{item['id']}"
    title = font(27, bold=True)
    left = 92
    draw.text(
        (left, 15),
        fit(draw, name, min(label_left, price_left) - left - 18, title),
        font=title,
        fill=TITLE_COLORS.get(item.get("q"), TEXT),
    )

    activity = history.trading.activity(history.listed, history.auctions)
    badge_face = font(14, bold=True)
    badge = activity.upper()
    badge_width = draw.textlength(badge, font=badge_face) + 32
    draw.rounded_rectangle((left, 50, left + badge_width, 73), radius=11, outline="#3a3a36")
    draw.ellipse((left + 8, 58, left + 15, 65), fill=ACTIVITY_COLORS.get(activity, MUTED))
    draw.text((left + 21, 54), badge, font=badge_face, fill=SUBTLE)
    details = item_details(item)
    left_details = left + badge_width + 9
    draw.text(
        (left_details, 53),
        fit(draw, details, price_left - left_details - 18, font(17)),
        font=font(17),
        fill=MUTED,
    )

    for line, y, limit in zip(
        sales_lines(history), (83, 107), (trend_left, quote_left), strict=True
    ):
        draw.text(
            (left, y), fit(draw, line, limit - left - 18, font(17)), font=font(17), fill=SUBTLE
        )
    if estimate:
        draw.line((18, 137, WIDTH - 19, 137), fill=BORDER)
        draw.text(
            (left, 148),
            fit(draw, estimate, WIDTH - left - 23, font(17)),
            font=font(17),
            fill=SUBTLE,
        )
    if chart:
        image.paste(chart, (0, header_height + 8))
    with BytesIO() as output:
        image.save(output, format="PNG")
        return output.getvalue()
