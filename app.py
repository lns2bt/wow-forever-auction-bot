import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

import aiohttp
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from vercel.cache import AsyncRuntimeCache

from auction_bot.admin import ADMIN_COMMAND, STORAGE_ERROR, admin_reply, can_manage_server
from auction_bot.admin_store import WINDOWS, AdminStore, StoreUnavailable
from auction_bot.commands import PriceRequest
from auction_bot.discord_http import EPHEMERAL, DiscordConfig, private_reply
from auction_bot.market import MarketClient, MarketError
from auction_bot.pricing import complete_price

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
        config = app.state.discord
        app.state.admin_store = (
            AdminStore.from_env(session, config.application_id) if config else None
        )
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
    channel_id = config.guild_channels[guild_id] if allowed_guild else None
    store = state.admin_store
    allowed_channel = in_channel(payload, channel_id)
    data = payload.get("data") or {}
    options = data.get("options", [])
    if interaction_type == AUTOCOMPLETE:
        choices = []
        if allowed_guild and (store is not None or allowed_channel) and data.get("name") == "price":
            choices = await price_choices(options, state.market, background)
        return {"type": AUTOCOMPLETE_RESULT, "data": {"choices": choices}}

    if not allowed_guild:
        return private_reply("The Auction House bot is not enabled on this server.")
    if interaction_type == APPLICATION_COMMAND and data.get("name") == ADMIN_COMMAND["name"]:
        return await admin_reply(payload, guild_id, channel_id, store)
    if store is None and not allowed_channel:
        return private_reply(f"Use `/price` in <#{channel_id}>.")
    if interaction_type == APPLICATION_COMMAND and data.get("name") != "price":
        return private_reply("Unknown command.")

    try:
        token = payload["token"]
        if not isinstance(token, str) or not token:
            raise ValueError("Missing interaction token.")
        if interaction_type == MESSAGE_COMPONENT:
            price_request = PriceRequest.from_component(data)
        else:
            price_request = PriceRequest.from_options(options)
    except (KeyError, TypeError):
        return private_reply("Invalid command options.")
    except ValueError as exc:
        if interaction_type == MESSAGE_COMPONENT:
            return private_reply("This price control is unavailable. Run `/price` again.")
        return private_reply(str(exc))

    if store is not None:
        try:
            access = await store.access(
                guild_id,
                channel_id,
                payload,
                consume=interaction_type == APPLICATION_COMMAND,
                manager=can_manage_server(payload),
            )
        except StoreUnavailable as exc:
            log.warning("Price access unavailable: %s", exc)
            return private_reply(STORAGE_ERROR)
        if access.scope == "off":
            message = (
                f"Use `/price` in <#{access.channel}>."
                if access.channel
                else "`/price` is currently paused."
            )
            return private_reply(message)
        if access.retry_at:
            where = "the AH channel" if access.scope == "ah" else "the rest of the server"
            return private_reply(
                f"Limit reached in {where} ({access.limit} / {WINDOWS[access.window]}). "
                f"Try again <t:{access.retry_at}:R>."
            )
        if access.scope == "server":
            price_request = replace(price_request, private=True)

    # Starlette sends the ACK before running this task in the same function invocation.
    background.add_task(complete_price, price_request, state.market, state.session, config, token)
    if (
        interaction_type == MESSAGE_COMPONENT
        and (payload.get("message") or {}).get("flags", 0) & EPHEMERAL
    ):
        # With this callback, @original refers to the existing private preview.
        return {"type": DEFERRED_UPDATE}
    return {"type": DEFERRED_REPLY, "data": {"flags": EPHEMERAL if price_request.private else 0}}


def in_channel(payload: dict, channel_id: str | None) -> bool:
    channel = payload.get("channel") or {}
    return channel_id is None or channel_id in (
        payload.get("channel_id"),
        channel.get("id"),
        channel.get("parent_id"),
    )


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
