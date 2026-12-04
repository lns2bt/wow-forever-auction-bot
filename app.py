import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

import aiohttp
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from vercel.cache import AsyncRuntimeCache, RuntimeCacheError

from auction_bot.commands import PICK_CONTROL_PREFIX, PriceRequest, parse_pick
from auction_bot.discord_http import EPHEMERAL, DiscordConfig, parse_discord_id, private_reply
from auction_bot.market import MarketClient, MarketError
from auction_bot.messages import joke_reply, text
from auction_bot.pricing import ReplyContext, complete_price
from auction_bot.quota import PRICE_LIMIT, PriceQuota

PING = 1
APPLICATION_COMMAND = 2
MESSAGE_COMPONENT = 3
AUTOCOMPLETE = 4
DEFERRED_REPLY = 5
DEFERRED_UPDATE = 6
AUTOCOMPLETE_RESULT = 8
CATALOG_DEADLINE = 1.6

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.discord = DiscordConfig.from_env()
    cache = (
        AsyncRuntimeCache(namespace="wow-forever-auction-bot-v1") if os.getenv("VERCEL") else None
    )
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as session:
        app.state.session = session
        app.state.market = MarketClient(session, cache)
        app.state.price_quota = PriceQuota(cache)
        yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.post("/api/interactions")
async def interactions(request: Request, background: BackgroundTasks) -> dict:
    state = request.app.state
    config = state.discord
    if config is None:
        raise HTTPException(503, "Discord is not configured.")

    body = await request.body()
    timestamps = request.headers.getlist("X-Signature-Timestamp")
    signatures = request.headers.getlist("X-Signature-Ed25519")
    if (
        len(timestamps) != 1
        or len(signatures) != 1
        or not config.valid_signature(body, timestamps[0], signatures[0])
    ):
        raise HTTPException(401, "Invalid Discord signature.")

    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise HTTPException(400, "Invalid interaction.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "Invalid interaction.")
    interaction_type = payload.get("type")
    if interaction_type == PING:
        return {"type": PING}
    if interaction_type not in (APPLICATION_COMMAND, MESSAGE_COMPONENT, AUTOCOMPLETE):
        raise HTTPException(400, "Unsupported interaction type.")
    if payload.get("application_id") != config.application_id:
        raise HTTPException(403, "Unexpected application.")

    guild_id = payload.get("guild_id")
    allowed_guild = isinstance(guild_id, str) and guild_id in config.guild_channels
    allowed = allowed_guild and config.allows_channel(guild_id, payload)
    data = payload.get("data") or {}
    options = data.get("options", [])
    if interaction_type == AUTOCOMPLETE:
        choices = []
        if allowed and data.get("name") == "price":
            choices = await price_choices(options, state.market, background)
        return {"type": AUTOCOMPLETE_RESULT, "data": {"choices": choices}}

    locale = payload.get("locale")
    if not allowed_guild:
        return private_reply(text("not_enabled", locale))
    if not allowed:
        hint = text("wrong_channel_hint", locale, channel=config.guild_channels[guild_id])
        return private_reply(joke_reply("wrong_channel", hint, locale))
    if interaction_type == APPLICATION_COMMAND and data.get("name") != "price":
        return private_reply("Unknown command.")

    custom_id = data.get("custom_id")
    picking = (
        interaction_type == MESSAGE_COMPONENT
        and isinstance(custom_id, str)
        and custom_id.startswith(PICK_CONTROL_PREFIX + ":")
    )
    context = ReplyContext(locale=locale if isinstance(locale, str) else None)
    try:
        token = payload["token"]
        if not isinstance(token, str) or not token:
            raise ValueError("Missing interaction token.")
        member_id = parse_discord_id(payload["member"]["user"]["id"], "Member ID")
        context = ReplyContext(locale=context.locale, owner=member_id)
        if picking:
            price_request, owner = parse_pick(data)
            if owner != member_id:
                return private_reply(
                    joke_reply("not_your_menu", text("not_your_menu_hint", locale), locale)
                )
        elif interaction_type == MESSAGE_COMPONENT:
            price_request = PriceRequest.from_component(data)
        else:
            price_request = PriceRequest.from_options(options)
            interaction_id = parse_discord_id(payload["id"], "Interaction ID")
    except (KeyError, TypeError):
        return private_reply(text("invalid_options", locale))
    except ValueError as exc:
        if interaction_type == MESSAGE_COMPONENT:
            return private_reply(
                joke_reply("stale_control", text("stale_control_hint", locale), locale)
            )
        return private_reply(str(exc))

    if interaction_type == APPLICATION_COMMAND:
        try:
            admitted, status = await state.price_quota.consume(
                config.application_id, guild_id, member_id, interaction_id
            )
        except (RuntimeCacheError, TimeoutError) as exc:
            log.warning("Price quota check failed: %s", type(exc).__name__)
            return private_reply(text("quota_check_failed", locale))
        if not admitted:
            hint = text("quota_hint", locale, retry_at=status.retry_at, limit=PRICE_LIMIT)
            return private_reply(joke_reply("quota", hint, locale))
        context = ReplyContext(locale=context.locale, owner=member_id, quota=status)

    # Starlette sends the ACK before running this task in the same function invocation.
    background.add_task(
        complete_price, price_request, state.market, state.session, config, token, context
    )
    if picking:
        # Replace the item menu with the price card in the same message.
        return {"type": DEFERRED_UPDATE}
    if (
        interaction_type == MESSAGE_COMPONENT
        and (payload.get("message") or {}).get("flags", 0) & EPHEMERAL
    ):
        # With this callback, @original refers to the existing private preview.
        return {"type": DEFERRED_UPDATE}
    return {"type": DEFERRED_REPLY, "data": {"flags": EPHEMERAL if price_request.private else 0}}


async def price_choices(
    options: list[dict], market: MarketClient, background: BackgroundTasks
) -> list[dict]:
    query = next(
        (
            option.get("value")
            for option in options
            if option.get("name") == "item" and option.get("focused")
        ),
        None,
    )
    if not isinstance(query, str) or not query.strip() or len(query) > 100:
        return []
    try:
        matches = await asyncio.wait_for(market.search(query), timeout=CATALOG_DEADLINE)
    except TimeoutError:
        # Keep the shared download alive after returning to Discord's autocomplete UI.
        background.add_task(market.warm_catalog)
        return []
    except MarketError:
        return []

    choices = []
    for match in matches[:25]:
        suffix = f" ({match.id})"
        choices.append({"name": match.name[: 100 - len(suffix)] + suffix, "value": str(match.id)})
    return choices


app.frontend("/", directory=Path(__file__).parent / "site", fallback=None)
