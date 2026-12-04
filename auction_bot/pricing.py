import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from statistics import median

import aiohttp

from .card import (
    StackCost,
    item_details,
    money_text,
    relative_change,
    render_price_card,
    sales_lines,
    trend_label,
)
from .commands import MAX_PICK_OPTIONS, PriceRequest, item_url, pick_menu, price_controls
from .discord_http import DiscordConfig, ReplyImage, edit_reply
from .market import (
    HOUR_MS,
    MARKET_NAME,
    PERIODS,
    ItemHistory,
    MarketClient,
    MarketError,
    search_key,
)
from .messages import joke_reply, search_egg, text
from .quota import PRICE_LIMIT, QuotaStatus

log = logging.getLogger(__name__)
GOLD = 0xF5C563
GREEN = 0x5DCE91
RED = 0xF17079


@dataclass(frozen=True)
class ReplyContext:
    """Who asked and how: the member's Discord locale, ID and remaining lookups."""

    locale: str | None = None
    owner: str | None = None
    quota: QuotaStatus | None = None


async def complete_price(
    request: PriceRequest,
    market: MarketClient,
    session: aiohttp.ClientSession,
    config: DiscordConfig,
    token: str,
    context: ReplyContext | None = None,
) -> None:
    context = context or ReplyContext()
    locale = context.locale
    try:
        message, image = await make_price_reply(request, market, context)
    except MarketError:
        hint = text("market_down_hint", locale)
        message, image = {"content": joke_reply("market_down", hint, locale)}, None
    except Exception:
        log.exception("Could not build the price reply")
        message, image = (
            {"content": joke_reply("broken", text("broken_hint", locale), locale)},
            None,
        )

    await edit_reply(session, config.application_id, token, message, image)


async def make_price_reply(
    request: PriceRequest, market: MarketClient, context: ReplyContext | None = None
) -> tuple[dict, ReplyImage | None]:
    context = context or ReplyContext()
    locale = context.locale
    item_id = request.item_id
    if item_id is None:
        matches = await market.search(request.item)
        needle = search_key(request.item)
        exact = [match for match in matches if search_key(match.name) == needle]
        candidates = exact or matches
        if not candidates:
            hint = text("no_match_hint", locale, query=request.item)
            egg = search_egg(request.item, locale)
            content = f"{egg}\n-# {hint}" if egg else joke_reply("no_match", hint, locale)
            return {"content": content}, None
        if len(candidates) > 1:
            return pick_reply(request, candidates, context), None
        item_id = candidates[0].id

    history = await market.history(item_id)
    if history is None:
        hint = text("no_history_hint", locale, item_id=item_id, market=MARKET_NAME)
        return {"content": joke_reply("no_history", hint, locale)}, None

    cutoff = history.snapshot - request.period * HOUR_MS
    points = [(time, ask) for time, ask in history.points if cutoff <= time <= history.snapshot]
    asks = [ask for _, ask in points if ask is not None]
    components = price_controls(item_id, request)
    if request.view == "details":
        embed = market_details_embed(history, request, asks)
        return {"embeds": [embed], "components": components}, None

    cost = stack_cost(history, request.quantity) if request.quantity is not None else None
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
            cost,
            show_chart=request.view == "chart",
        )
    except Exception:
        log.exception("Could not render the price card for item %s", item_id)
        embed = price_embed(history, request, asks, with_image=False)
        return {"embeds": [embed], "components": components}, None

    embed = price_embed(history, request, asks, with_image=True)
    if context.quota is not None:
        left = text("quota_left", locale, remaining=context.quota.remaining, limit=PRICE_LIMIT)
        embed["footer"]["text"] = f"{MARKET_NAME} · auctionhouse.tk.gg · {left}"
    details = [
        item_name(history),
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
    message = {"embeds": [embed], "components": components}
    return message, ReplyImage(data, ". ".join(part for part in details if part))


def pick_reply(request: PriceRequest, candidates: list, context: ReplyContext) -> dict:
    locale = context.locale
    lines = [text("pick_prompt", locale, count=len(candidates), query=request.item)]
    if len(candidates) > MAX_PICK_OPTIONS:
        lines.append("-# " + text("pick_more", locale, shown=MAX_PICK_OPTIONS))
    if context.owner is None:
        # Without a known owner, nobody could safely be allowed to use the menu.
        names = ", ".join(f"{match.name} (`{match.id}`)" for match in candidates[:4])
        return {"content": f"{lines[0]} {names}"}
    placeholder = text("pick_placeholder", locale)
    return {
        "content": "\n".join(lines),
        "components": pick_menu(context.owner, request, candidates, placeholder),
    }


def price_embed(
    history: ItemHistory, request: PriceRequest, asks: list[int], *, with_image: bool
) -> dict:
    label = PERIODS[request.period]
    trend, color = price_trend(asks)
    if with_image:
        # The card already shows the item, price and trend; avoid repeating them as text.
        return {
            "color": color,
            "image": {"url": "attachment://price.png"},
            **snapshot_footer(history),
        }

    embed = item_embed(history)
    embed["description"] = (
        f"Lowest ask: **{latest_ask(history)}** · {label}: {trend or 'Not enough data'}"
    )
    embed["color"] = color

    details = item_details(history.item)
    if details:
        embed["description"] += f"\n{details}"
    fields = []
    if history.listed is not None:
        fields.append({"name": "Units listed", "value": f"{history.listed:,}", "inline": True})
    if asks:
        low, high = money_text(min(asks)), money_text(max(asks))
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
                "value": estimate_cost(history, request.quantity),
            }
        )

    embed["fields"] = fields
    return embed


def item_name(history: ItemHistory) -> str:
    return history.item.get("name") or f"Item #{history.item['id']}"


def snapshot_footer(history: ItemHistory) -> dict:
    return {
        "timestamp": datetime.fromtimestamp(history.snapshot / 1000, UTC).isoformat(),
        "footer": {"text": f"{MARKET_NAME} · auctionhouse.tk.gg · Snapshot"},
    }


def item_embed(history: ItemHistory) -> dict:
    return {
        "title": item_name(history),
        "url": item_url(history.item["id"]),
        **snapshot_footer(history),
    }


def latest_ask(history: ItemHistory) -> str:
    if history.ask is not None:
        return money_text(history.ask)
    return "Not listed" if history.listed == 0 else "Unavailable"


def market_details_embed(history: ItemHistory, request: PriceRequest, asks: list[int]) -> dict:
    embed = item_embed(history)
    label = PERIODS[request.period]
    embed["description"] = f"**Market details · {label}**\nLowest ask: **{latest_ask(history)}**"
    embed["color"] = GOLD

    benchmark = "Not enough data (needs two snapshots with offers)"
    if len(asks) >= 2:
        typical = median(asks)
        benchmark = f"**{money_text(int(typical + 0.5))}** · {len(asks):,} snapshots with offers"
        if history.ask is not None:
            change = relative_change(typical, history.ask)
            if change == 0:
                benchmark += "\nCurrent ask is at the median."
            elif change is not None:
                direction = "above" if change > 0 else "below"
                benchmark += f"\nCurrent ask is **{percent_magnitude(change)} {direction}**."

    supply = "Unavailable" if history.listed is None else f"{history.listed:,}"
    if history.book and history.ask == history.book[0][0]:
        supply += f"\n{history.book[0][1]:,} at the lowest ask"

    trading = history.trading
    volume = "Unavailable" if trading.sold_24h is None else f"{trading.sold_24h:,} units"
    if trading.average_paid is not None:
        volume += f"\nAvg. paid: {money_text(trading.average_paid)}"
    embed["fields"] = [
        {"name": f"{label} median lowest ask", "value": benchmark},
        {"name": "Units listed", "value": supply, "inline": True},
        {"name": "24h sales (inferred)", "value": volume, "inline": True},
    ]
    return embed


def percent_magnitude(change: float) -> str:
    return f"{abs(change):,.1f}%" if abs(change) >= 0.1 else "<0.1%"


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
    indicator, color = ("🟢", GREEN) if change > 0 else ("🔴", RED)
    return f"{indicator} **{direction} {percent_magnitude(change)}**", color


def stack_cost(history: ItemHistory, quantity: int) -> StackCost:
    if history.book is None:
        return StackCost(quantity, None, "No order book for the latest snapshot.")

    remaining = quantity
    total = 0
    for price, available in history.book:
        taken = min(remaining, available)
        total += taken * price
        remaining -= taken
        if remaining == 0:
            return StackCost(quantity, total, f"avg {money_text(-(-total // quantity))} each")

    visible = quantity - remaining
    if history.more_price_levels:
        note = f"Only {visible:,} units in the visible price levels; total unavailable."
    else:
        note = f"Only {visible:,} units were listed; total unavailable."
    return StackCost(quantity, None, note)


def estimate_cost(history: ItemHistory, quantity: int) -> str:
    cost = stack_cost(history, quantity)
    if cost.total is None:
        return cost.note
    return f"{money_text(cost.total)} at the snapshot's lowest offers"
