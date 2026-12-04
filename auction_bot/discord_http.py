import json
import logging
import os
from dataclasses import dataclass
from time import time
from urllib.parse import quote

import aiohttp
from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey

API = "https://discord.com/api/v10"
EPHEMERAL = 1 << 6
NO_MENTIONS = {"parse": []}

log = logging.getLogger(__name__)


def discord_id(setting: str, *, optional: bool = False) -> str | None:
    value = os.getenv(setting, "").strip()
    if optional and not value:
        return None
    if (
        not value.isascii()
        or not value.isdecimal()
        or len(value) > 20
        or not 1 <= int(value) < 2**64
    ):
        raise ValueError(f"Set {setting} to a valid Discord ID.")
    return str(int(value))


@dataclass(frozen=True)
class CoinIcons:
    gold: str = "🟡"
    silver: str = "⚪"

    @classmethod
    def from_env(cls) -> "CoinIcons":
        defaults = cls()
        gold_id = discord_id("DISCORD_GOLD_EMOJI_ID", optional=True)
        silver_id = discord_id("DISCORD_SILVER_EMOJI_ID", optional=True)
        return cls(
            gold=f"<:ah_gold:{gold_id}>" if gold_id else defaults.gold,
            silver=f"<:ah_silver:{silver_id}>" if silver_id else defaults.silver,
        )


@dataclass(frozen=True)
class DiscordConfig:
    application_id: str
    guild_id: str
    channel_id: str | None
    verify_key: VerifyKey
    coins: CoinIcons

    @classmethod
    def from_env(cls) -> "DiscordConfig | None":
        public_key = os.getenv("DISCORD_PUBLIC_KEY", "").strip()
        if not public_key:
            return None
        try:
            verify_key = VerifyKey(bytes.fromhex(public_key))
        except ValueError as exc:
            raise ValueError(
                "Set DISCORD_PUBLIC_KEY to the Discord application's public key."
            ) from exc

        return cls(
            application_id=discord_id("DISCORD_APPLICATION_ID"),
            guild_id=discord_id("DISCORD_GUILD_ID"),
            channel_id=discord_id("DISCORD_CHANNEL_ID", optional=True),
            verify_key=verify_key,
            coins=CoinIcons.from_env(),
        )

    def valid_signature(self, body: bytes, timestamp: str, signature: str) -> bool:
        try:
            # Discord signs the original body with the timestamp prepended.
            if abs(time() - int(timestamp)) > 300:
                return False
            self.verify_key.verify(timestamp.encode("ascii") + body, bytes.fromhex(signature))
        except (ValueError, BadSignatureError):
            return False
        return True

    def allows_channel(self, payload: dict) -> bool:
        if self.channel_id is None:
            return True
        channel = payload.get("channel") or {}
        return self.channel_id in (
            payload.get("channel_id"),
            channel.get("id"),
            channel.get("parent_id"),
        )


def private_reply(content: str) -> dict:
    return {
        "type": 4,
        "data": {"content": content, "flags": EPHEMERAL, "allowed_mentions": NO_MENTIONS},
    }


@dataclass(frozen=True)
class ReplyImage:
    data: bytes
    description: str


async def edit_reply(
    session: aiohttp.ClientSession,
    application_id: str,
    token: str,
    message: dict,
    image: ReplyImage | None = None,
) -> None:
    # PATCH the original reply so repeated deliveries cannot post extra messages.
    url = f"{API}/webhooks/{application_id}/{quote(token, safe='')}/messages/@original"
    payload = {**message, "allowed_mentions": NO_MENTIONS}
    if image is None:
        body = {"json": payload}
    else:
        payload["attachments"] = [
            {"id": 0, "filename": "price.png", "description": image.description[:1024]}
        ]
        form = aiohttp.FormData()
        form.add_field("payload_json", json.dumps(payload))
        form.add_field("files[0]", image.data, filename="price.png", content_type="image/png")
        body = {"data": form}

    try:
        async with session.patch(url, **body) as response:
            if not response.ok:
                log.warning(
                    "Discord could not edit the interaction reply (HTTP %s)", response.status
                )
    except (aiohttp.ClientError, TimeoutError) as exc:
        # Exception messages can contain the webhook URL and its token.
        log.warning("Discord reply request failed: %s", type(exc).__name__)
