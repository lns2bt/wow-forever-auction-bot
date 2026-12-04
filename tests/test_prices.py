import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from PIL import Image, ImageFont

from auction_bot.card import font, money_parts, money_text, sales_lines
from auction_bot.commands import DEFAULT_PERIOD, PriceRequest
from auction_bot.discord_http import ReplyImage, edit_reply
from auction_bot.market import CATALOG_PATH, HOUR_MS, ItemMatch, MarketClient
from auction_bot.messages import QUIPS
from auction_bot.pricing import (
    GREEN,
    RED,
    ReplyContext,
    estimate_cost,
    make_price_reply,
    price_trend,
)
from auction_bot.quota import QuotaStatus

SNAPSHOT = 1796339923000
ICON = "https://render.worldofwarcraft.com/forever-us/icons/56/132889.jpg"
HISTORY = {
    "house": {"snapshot": SNAPSHOT},
    "item": {
        "id": 2589,
        "name": "Linen Cloth",
        "q": "COMMON",
        "sub": "Cloth",
        "sell": 13,
        "icon": ICON,
    },
    "series": {
        "t": [SNAPSHOT - 80 * HOUR_MS, SNAPSHOT - HOUR_MS, SNAPSHOT],
        "ask": [20, 33, 25],
        "listed": [15, 5, 6],
        "listings": [2, 1, 2],
        "sold": [5, 2, 3],
        "value": [100, 50, 90],
    },
    "book": [[25, 2, 1], [29, 4, 1]],
    "bookMore": 0,
    "bookT": SNAPSHOT,
}


def test_stack_cost_walks_the_order_book_and_reports_incomplete_depth():
    history = MarketClient._parse_history(HISTORY)
    assert estimate_cost(history, 4) == "1s 8c at the snapshot's lowest offers"
    assert estimate_cost(history, 7) == "Only 6 units were listed; total unavailable."
    assert estimate_cost(replace(history, more_price_levels=True), 7) == (
        "Only 6 units in the visible price levels; total unavailable."
    )
    assert estimate_cost(replace(history, book=None), 7) == (
        "No order book for the latest snapshot."
    )


def test_price_format_uses_letters_for_all_three_denominations():
    assert money_text(123456) == "12g 34s 56c"
    assert money_text(10_001) == "1g 1c"
    assert money_text(15) == "15c"
    assert money_text(0) == "0c"
    assert money_parts(123456) == [
        ("12", "g", "#ffd35c"),
        ("34", "s", "#c9ced6"),
        ("56", "c", "#e0915a"),
    ]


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


def test_snapshot_stats_use_inferred_sales_from_the_last_day():
    history = MarketClient._parse_history(HISTORY)
    assert history.next_ask == 29
    assert history.trading.sold_24h == 5
    assert history.trading.average_paid == 28
    assert history.trading.activity(history.listed, history.auctions) == "Active"
    assert sales_lines(history) == (
        "5 sold in 24h (inferred) · avg 28c",
        "6 units listed (<1 day of supply)",
    )


def test_prices_use_the_same_quote_card_with_or_without_the_chart():
    assert font(17).layout_engine == ImageFont.Layout.BASIC
    history = MarketClient._parse_history(HISTORY)
    market = SimpleNamespace(
        history=AsyncMock(return_value=history), item_icon=AsyncMock(return_value=None)
    )
    summary = PriceRequest("2589", 24, 4, "summary", False)
    message, image = asyncio.run(make_price_reply(summary, market))
    embed = message["embeds"][0]
    assert embed["image"]["url"] == "attachment://price.png"
    assert embed["color"] == RED
    # The card carries the name, price and trend; the embed does not repeat them.
    assert {"title", "description", "thumbnail"}.isdisjoint(embed)
    assert embed["footer"]["text"].startswith("EU Horde PvP")
    assert image.description.startswith("Linen Cloth. Cloth. Lowest ask: 25c.")
    assert "24h trend: −8c (−24.2%)" in image.description
    assert "Estimated cost · 4 units: 1s 8c" in image.description
    explore, link = message["components"][0]["components"]
    assert explore["label"] == "Explore"
    assert link == {
        "type": 2,
        "style": 5,
        "label": "Auction House",
        "url": "https://auctionhouse.tk.gg/m/eu-2-113/2589",
    }
    with Image.open(BytesIO(image.data)) as png:
        # Header, quote strip and stack cost, rendered at 2× for sharp text.
        assert png.size == (1040, 240)

    request = replace(summary, period=DEFAULT_PERIOD, view="chart")
    message, image = asyncio.run(make_price_reply(request, market))
    embed = message["embeds"][0]
    assert embed["image"]["url"] == "attachment://price.png"
    assert "title" not in embed and "description" not in embed
    assert "7d trend: +5c (+25.0%)" in image.description
    assert embed["color"] == GREEN
    with Image.open(BytesIO(image.data)) as png:
        assert png.format == "PNG"
        assert png.size == (1040, 476)


def test_render_failure_still_returns_a_readable_discord_embed(monkeypatch):
    history = MarketClient._parse_history(HISTORY)
    market = SimpleNamespace(
        history=AsyncMock(return_value=history), item_icon=AsyncMock(return_value=None)
    )
    request = PriceRequest("2589", 24, 4, "summary", False)
    render = Mock(side_effect=RuntimeError("test render failure"))
    monkeypatch.setattr("auction_bot.pricing.render_price_card", render)
    message, image = asyncio.run(make_price_reply(request, market))
    embed = message["embeds"][0]
    assert image is None
    assert embed["title"] == "Linen Cloth"
    assert "thumbnail" not in embed
    assert embed["description"].startswith("Lowest ask: **25c** · 24h:")
    assert embed["fields"][-1]["value"].startswith("1s 8c")


def test_market_details_compare_to_the_selected_periods_median_and_show_depth_and_sales():
    history = MarketClient._parse_history(HISTORY)
    market = SimpleNamespace(history=AsyncMock(return_value=history), item_icon=AsyncMock())
    request = PriceRequest("2589", 24, None, "details", True)
    message, image = asyncio.run(make_price_reply(request, market))

    assert image is None
    embed = message["embeds"][0]
    assert embed["description"] == "**Market details · 24h**\nLowest ask: **25c**"
    fields = {field["name"]: field["value"] for field in embed["fields"]}
    assert fields["24h median lowest ask"] == (
        "**29c** · 2 snapshots with offers\nCurrent ask is **13.8% below**."
    )
    assert fields["Units listed"] == "6\n2 at the lowest ask"
    assert fields["24h sales (inferred)"] == "5 units\nAvg. paid: 28c"
    menu = message["components"][0]["components"][0]
    assert menu["type"] == 3
    assert [option["label"] for option in menu["options"]] == [
        "Chart · 24h",
        "Chart · 7d",
        "Chart · 14d",
        "Chart · 30d",
        "Market details",
    ]
    link = message["components"][1]["components"][0]
    assert link["style"] == 5 and link["url"].endswith("/m/eu-2-113/2589")
    assert [option["value"] for option in menu["options"] if option["default"]] == ["details"]
    market.item_icon.assert_not_awaited()

    message, _ = asyncio.run(make_price_reply(replace(request, period=168), market))
    assert "Current ask is at the median." in message["embeds"][0]["fields"][0]["value"]


def test_market_details_do_not_compare_a_delisted_item_or_invent_sales():
    history = MarketClient._parse_history(
        {
            **HISTORY,
            "series": {"t": [SNAPSHOT - HOUR_MS], "ask": [25], "listed": [10]},
            "book": [],
        }
    )
    market = SimpleNamespace(history=AsyncMock(return_value=history))
    request = PriceRequest("2589", 24, None, "details", True)
    message, image = asyncio.run(make_price_reply(request, market))
    embed = message["embeds"][0]
    assert image is None and "**Not listed**" in embed["description"]
    fields = {field["name"]: field["value"] for field in embed["fields"]}
    assert fields["24h median lowest ask"].startswith("Not enough data")
    assert fields["Units listed"] == "0"
    assert fields["24h sales (inferred)"] == "Unavailable"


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
    picture = ReplyImage(b"test-image", "Linen Cloth, lowest ask: 1s")
    asyncio.run(edit_reply(session, "123", "one-time-token", {"content": "Price"}, picture))
    body = b"".join(sent)
    assert b'name="payload_json"' in body and b'"allowed_mentions": {"parse": []}' in body
    assert b'name="files[0]"; filename="price.png"' in body
    assert b'"description": "Linen Cloth, lowest ask: 1s"' in body
    assert b"test-image" in body


def test_discord_edit_clears_the_previous_image_for_a_text_view():
    @asynccontextmanager
    async def patch(url, *, json):
        assert url.endswith("/messages/@original")
        assert json["attachments"] == []
        assert json["embeds"] == [{"title": "Market details"}]
        assert json["content"] is None
        yield SimpleNamespace(ok=True)

    session = SimpleNamespace(patch=patch)
    asyncio.run(edit_reply(session, "123", "test-token", {"embeds": [{"title": "Market details"}]}))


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


def test_ambiguous_names_offer_an_item_menu_to_the_member_who_asked():
    matches = [ItemMatch(id_, f"Arcanite {id_}") for id_ in range(1, 31)]
    market = SimpleNamespace(search=AsyncMock(return_value=matches))
    request = PriceRequest("arcanite", 168, None, "chart", True)
    message, image = asyncio.run(
        make_price_reply(request, market, ReplyContext(locale="en-GB", owner="500"))
    )
    assert image is None
    assert message["content"] == (
        "**30 items** match “arcanite”. Pick one:\n"
        "-# Showing the first 25. Type more of the name to narrow it down."
    )
    menu = message["components"][0]["components"][0]
    assert menu["custom_id"] == "pick:v1:500:168:0:chart:1"
    assert len(menu["options"]) == 25
    assert menu["options"][0] == {"label": "Arcanite 1", "value": "1", "description": "Item ID 1"}


def test_missing_items_get_a_joke_and_a_plain_hint_and_some_searches_an_easter_egg():
    market = SimpleNamespace(search=AsyncMock(return_value=[]))
    message, _ = asyncio.run(
        make_price_reply(PriceRequest("Linnen", 168, None, "chart", False), market)
    )
    joke, hint = message["content"].split("\n")
    assert joke in QUIPS["no_match"]["en"]
    assert hint == "-# No English item name matches “Linnen”. Try the autocomplete or an item ID."

    request = PriceRequest("  PLUMBUS ", 168, None, "chart", False)
    message, _ = asyncio.run(make_price_reply(request, market, ReplyContext(locale="de")))
    assert message["content"].startswith("Jeder hat schon einen Plumbus zu Hause.")


def test_price_card_footer_shows_the_remaining_lookups():
    history = MarketClient._parse_history(HISTORY)
    market = SimpleNamespace(
        history=AsyncMock(return_value=history), item_icon=AsyncMock(return_value=None)
    )
    request = PriceRequest("2589", 24, None, "summary", False)
    context = ReplyContext(owner="500", quota=QuotaStatus(remaining=4))
    message, _ = asyncio.run(make_price_reply(request, market, context))
    footer = message["embeds"][0]["footer"]["text"]
    assert footer == "EU Horde PvP · auctionhouse.tk.gg · 4/6 lookups left"
    context = ReplyContext(locale="de", quota=QuotaStatus(remaining=0, retry_at=1))
    message, _ = asyncio.run(make_price_reply(request, market, context))
    assert message["embeds"][0]["footer"]["text"].endswith("0/6 Abfragen übrig")
