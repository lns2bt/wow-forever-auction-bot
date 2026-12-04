import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from PIL import Image

from auction_bot.commands import DEFAULT_PERIOD, PriceRequest
from auction_bot.discord_http import CoinIcons, edit_reply
from auction_bot.market import CATALOG_PATH, HOUR_MS, MarketClient
from auction_bot.pricing import (
    GREEN,
    RED,
    estimate_cost,
    format_price,
    make_price_reply,
    price_trend,
)

SNAPSHOT = 1796339923000
COINS = CoinIcons()
HISTORY = {
    "house": {"snapshot": SNAPSHOT},
    "item": {"id": 2589, "name": "Linen Cloth", "q": "COMMON", "sub": "Cloth"},
    "series": {
        "t": [SNAPSHOT - 80 * HOUR_MS, SNAPSHOT - HOUR_MS, SNAPSHOT],
        "ask": [20, 33, 25],
        "listed": [15, 5, 6],
    },
    "book": [[25, 2, 1], [29, 4, 1]],
    "bookMore": 0,
    "bookT": SNAPSHOT,
}


def test_stack_cost_walks_the_order_book_and_reports_incomplete_depth():
    history = MarketClient._parse_history(HISTORY)
    assert estimate_cost(history, 4, COINS) == "**1s** ⚪ at the snapshot's lowest offers"
    assert estimate_cost(history, 7, COINS) == "Only 6 units were listed; total unavailable."
    assert estimate_cost(replace(history, more_price_levels=True), 7, COINS) == (
        "Only 6 units in the visible price levels; total unavailable."
    )
    assert estimate_cost(replace(history, book=None), 7, COINS) == (
        "No order book for the latest snapshot."
    )


def test_price_format_uses_coin_icons_and_omits_copper(monkeypatch):
    monkeypatch.setenv("DISCORD_GOLD_EMOJI_ID", "123")
    monkeypatch.setenv("DISCORD_SILVER_EMOJI_ID", "456")
    coins = CoinIcons.from_env()
    assert format_price(123456, coins) == "**12g** <:ah_gold:123> **34s** <:ah_silver:456>"
    assert format_price(15, COINS) == "**<1s** ⚪"
    assert format_price(0, COINS) == "**0s** ⚪"


def test_trend_needs_two_asks_and_handles_flat_prices():
    assert price_trend([200])[0] is None
    assert price_trend([200, 200])[0] == "➖ **Unchanged**"
    assert price_trend([1_000_000, 999_999])[0] == "🔴 **Down <0.1%**"


def test_delisted_item_does_not_display_last_offer_as_current():
    history = MarketClient._parse_history(
        {
            **HISTORY,
            "series": {"t": [SNAPSHOT - HOUR_MS], "ask": [25], "listed": [10]},
            "book": [],
        }
    )
    assert history.ask is None and history.listed == 0


def test_prices_include_a_png_only_in_chart_view():
    history = MarketClient._parse_history(HISTORY)
    market = SimpleNamespace(history=AsyncMock(return_value=history))
    summary = PriceRequest("2589", 24, 4, "summary", False)
    message, image = asyncio.run(make_price_reply(summary, market, COINS))
    embed = message["embeds"][0]
    assert image is None and "image" not in embed
    assert embed["fields"][2]["value"] == "**<1s** ⚪"
    assert embed["fields"][3]["value"].startswith("**1s**")
    assert embed["description"].endswith("🔴 **Down 24.2%** · 24h trend")
    assert embed["color"] == RED

    request = replace(summary, period=DEFAULT_PERIOD, view="chart")
    message, image = asyncio.run(make_price_reply(request, market, COINS))
    embed = message["embeds"][0]
    assert embed["image"]["url"] == "attachment://price.png"
    assert embed["description"].endswith("🟢 **Up 25.0%** · 7d trend")
    assert embed["color"] == GREEN
    with Image.open(BytesIO(image)) as png:
        assert png.format == "PNG"
        assert png.size == (732, 264)


def test_discord_edit_serializes_binary_and_mentions():
    sent = []

    class Writer:
        async def write(self, data):
            sent.append(data)

    @asynccontextmanager
    async def patch(url, *, data):
        assert url.endswith("/webhooks/123/one-time-token/messages/@original")
        await data().write(Writer())
        yield SimpleNamespace(ok=True)

    session = SimpleNamespace(patch=patch)
    asyncio.run(edit_reply(session, "123", "one-time-token", {"content": "Price"}, b"test-image"))
    body = b"".join(sent)
    assert b'name="payload_json"' in body and b'"allowed_mentions": {"parse": []}' in body
    assert b'name="files[0]"; filename="price.png"' in body
    assert b"test-image" in body


def test_catalog_cache_shares_work_within_and_across_instances():
    cache_entries = {}

    async def set_entry(key, entry, _options):
        # Simulate the shared cache's JSON round trip.
        cache_entries[key] = json.loads(json.dumps(entry))

    async def check():
        shared = SimpleNamespace(get=AsyncMock(side_effect=cache_entries.get), set=set_entry)
        market = MarketClient(None, shared)
        catalog = market._compact_catalog(
            {"items": [{"id": 2589, "name": "Linen Cloth"}, {"id": 101, "name": "Linen Cloak"}]}
        )
        market._download = AsyncMock(return_value=catalog)
        results, _ = await asyncio.gather(market.search("linen cloth"), market.search("linen"))
        market._download.assert_awaited_once_with(CATALOG_PATH)
        assert results[0].id == 2589

        cold_instance = MarketClient(Mock(), shared)
        assert (await cold_instance.search("2589"))[0].name == "Linen Cloth"
        cold_instance._session.get.assert_not_called()

    asyncio.run(check())
