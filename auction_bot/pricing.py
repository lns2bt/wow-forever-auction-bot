import asyncio
import logging
from datetime import UTC, datetime

import aiohttp

from .card import (
    item_details,
    money_parts,
    money_text,
    relative_change,
    render_price_card,
    sales_lines,
    trend_label,
)
from .commands import PriceRequest
from .discord_http import CoinIcons, DiscordConfig, ReplyImage, edit_reply
from .market import (
    HOUR_MS,
    MARKET_KEY,
    MARKET_NAME,
    ORIGIN,
    PERIODS,
    ItemHistory,
    MarketClient,
    MarketError,
    search_key,
)

log = logging.getLogger(__name__)
GOLD = 0xF5C563
GREEN = 0x5DCE91
RED = 0xF17079


async def complete_price(
    request: PriceRequest,
    market: MarketClient,
    session: aiohttp.ClientSession,
    config: DiscordConfig,
    token: str,
) -> None:
    try:
        message, image = await make_price_reply(request, market, config.coins)
    except MarketError:
        message, image = (
            {"content": "Auction House is temporarily unavailable. Try again shortly."},
            None,
        )
    except Exception:
        log.exception("Could not build the price reply")
        message, image = {"content": "Could not build the price reply. Try again shortly."}, None

    await edit_reply(session, config.application_id, token, message, image)


async def make_price_reply(
    request: PriceRequest, market: MarketClient, coins: CoinIcons
) -> tuple[dict, ReplyImage | None]:
    item_id = request.item_id
    if item_id is None:
        matches = await market.search(request.item)
        needle = search_key(request.item)
        exact = [match for match in matches if search_key(match.name) == needle]
        candidates = exact or matches
        if not candidates:
            return {"content": "No match in the market's English item names. Try an item ID."}, None
        if len(candidates) > 1:
            names = ", ".join(f"{match.name} (`{match.id}`)" for match in candidates[:4])
            return {
                "content": f"Several items match: {names}. Select a suggestion or enter an ID."
            }, None
        item_id = candidates[0].id

    history = await market.history(item_id)
    if history is None:
        return {"content": f"No history for item `{item_id}` on {MARKET_NAME}."}, None

    cutoff = history.snapshot - request.period * HOUR_MS
    points = [(time, ask) for time, ask in history.points if cutoff <= time <= history.snapshot]
    asks = [ask for _, ask in points if ask is not None]
    embed = price_embed(history, request, asks, coins)
    estimate = (
        f"Estimated cost · {request.quantity:,} units: {estimate_cost(history, request.quantity)}"
        if request.quantity is not None
        else None
    )
    try:
        icon = await market.item_icon(history.item.get("icon"))
        data = await asyncio.to_thread(
            render_price_card,
            history,
            request.period,
            points,
            asks,
            icon,
            estimate,
            show_chart=request.view == "chart",
        )
    except Exception:
        log.exception("Could not render the price card for item %s", item_id)
        return {"embeds": [embed]}, None

    details = [
        embed["title"],
        item_details(history.item),
        f"Lowest ask: {money_text(history.ask)}",
        *sales_lines(history),
        f"Next ask: {money_text(history.next_ask)}",
        f"Vendor bid: {money_text(history.item.get('sell') or None)}",
    ]
    if len(asks) >= 2:
        details.append(f"{PERIODS[request.period]} trend: {trend_label(asks)[0]}")
        details.append(f"Ask range: {money_text(min(asks))} – {money_text(max(asks))}")
    if estimate:
        details.append(estimate)
    image_embed = {key: embed[key] for key in ("color", "timestamp", "footer")}
    image_embed["image"] = {"url": "attachment://price.png"}
    link = {"type": 2, "style": 5, "label": "Open in Auction House", "url": embed["url"]}
    message = {"embeds": [image_embed], "components": [{"type": 1, "components": [link]}]}
    return message, ReplyImage(data, ". ".join(part for part in details if part))


def price_embed(
    history: ItemHistory, request: PriceRequest, asks: list[int], coins: CoinIcons
) -> dict:
    item = history.item
    item_id = item["id"]
    quality = item.get("q")
    kind = item.get("sub") or item.get("cls")
    details = [quality.title() if quality else None, kind, f"ID {item_id}"]

    if history.ask is not None:
        latest = format_price(history.ask, coins)
    elif history.listed == 0:
        latest = "Not listed"
    else:
        latest = "Unavailable"
    fields = [{"name": "Lowest ask per unit", "value": latest, "inline": True}]
    if history.listed is not None:
        fields.append({"name": "Units listed", "value": f"{history.listed:,}", "inline": True})

    label = PERIODS[request.period]
    if asks:
        low, high = format_price(min(asks), coins), format_price(max(asks), coins)
        price_range = low if low == high else f"{low} – {high}"
        fields.append({"name": f"{label} ask range", "value": price_range, "inline": True})
    else:
        fields.append(
            {"name": f"{label} history", "value": "No asks in this period", "inline": True}
        )

    if request.quantity is not None:
        fields.append(
            {
                "name": f"Estimated cost · {request.quantity:,} units",
                "value": estimate_cost(history, request.quantity, coins),
            }
        )

    description = " · ".join(detail for detail in details if detail)
    trend, color = price_trend(asks)
    if trend:
        description += f"\n{trend} · {label} trend"

    embed = {
        "title": item.get("name") or f"Item #{item_id}",
        "url": f"{ORIGIN}/m/{MARKET_KEY}/{item_id}",
        "description": description,
        "color": color,
        "timestamp": datetime.fromtimestamp(history.snapshot / 1000, UTC).isoformat(),
        "footer": {"text": f"{MARKET_NAME} · auctionhouse.tk.gg · Snapshot"},
        "fields": fields,
    }
    if item.get("icon"):
        embed["thumbnail"] = {"url": item["icon"]}
    return embed


def format_price(copper: int, coins: CoinIcons) -> str:
    icons = {"g": coins.gold, "s": coins.silver}
    return " ".join(
        f"**{amount}{unit}**\N{NO-BREAK SPACE}{icons[unit]}"
        for amount, unit, _ in money_parts(copper)
    )


def price_trend(asks: list[int]) -> tuple[str | None, int]:
    if len(asks) < 2:
        return None, GOLD
    first, last = asks[0], asks[-1]
    if first == last:
        return "➖ **Unchanged**", GOLD
    if first == 0:
        return "🟢 **Up**", GREEN

    change = relative_change(first, last)
    direction = "Up" if change > 0 else "Down"
    magnitude = f"{abs(change):,.1f}%" if abs(change) >= 0.1 else "<0.1%"
    indicator, color = ("🟢", GREEN) if change > 0 else ("🔴", RED)
    return f"{indicator} **{direction} {magnitude}**", color


def estimate_cost(history: ItemHistory, quantity: int, coins: CoinIcons | None = None) -> str:
    if history.book is None:
        return "No order book for the latest snapshot."

    remaining = quantity
    total = 0
    for price, available in history.book:
        taken = min(remaining, available)
        total += taken * price
        remaining -= taken
        if remaining == 0:
            price = money_text(total) if coins is None else format_price(total, coins)
            return f"{price} at the snapshot's lowest offers"

    visible = quantity - remaining
    if history.more_price_levels:
        return f"Only {visible:,} units in the visible price levels; total unavailable."
    return f"Only {visible:,} units were listed; total unavailable."
