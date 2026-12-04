import json
import logging
import os
import re
from dataclasses import dataclass
from time import time
from urllib.parse import quote

import aiohttp
from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey

API = "https://discord.com/api/v10"
EPHEMERAL = 1 << 6
NO_MENTIONS = {"parse": []}
SIGNATURE_HEX = re.compile(r"[0-9a-fA-F]{128}")
TIMESTAMP_DECIMAL = re.compile(r"[0-9]{1,12}")

log = logging.getLogger(__name__)


def parse_discord_id(value: object, label: str) -> str:
    if (
        not isinstance(value, str)
        or not value.isascii()
        or not value.isdecimal()
        or len(value) > 20
        or not 1 <= int(value) < 2**64
    ):
        raise ValueError(f"{label} must be a valid Discord ID.")
    return str(int(value))


def discord_id(setting: str) -> str:
    return parse_discord_id(os.getenv(setting, "").strip(), setting)


def configured_guilds() -> dict[str, str | None]:
    value = os.getenv("DISCORD_GUILDS", "").strip()
    if not value:
        channel = os.getenv("DISCORD_CHANNEL_ID", "").strip()
        return {
            discord_id("DISCORD_GUILD_ID"): (
                parse_discord_id(channel, "DISCORD_CHANNEL_ID") if channel else None
            )
        }

    try:
        guilds = json.loads(value)
    except ValueError as exc:
        raise ValueError(
            "Set DISCORD_GUILDS to a JSON object of server IDs and channel IDs."
        ) from exc
    if not isinstance(guilds, dict) or not guilds:
        raise ValueError("DISCORD_GUILDS must be a non-empty JSON object.")

    return {
        parse_discord_id(guild, "Each DISCORD_GUILDS server ID"): (
            parse_discord_id(channel, "Each DISCORD_GUILDS channel ID")
            if channel is not None
            else None
        )
        for guild, channel in guilds.items()
    }


@dataclass(frozen=True)
class DiscordConfig:
    application_id: str
    guild_channels: dict[str, str | None]
    verify_key: VerifyKey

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
            guild_channels=configured_guilds(),
            verify_key=verify_key,
        )

    def valid_signature(self, body: bytes, timestamp: str, signature: str) -> bool:
        if not TIMESTAMP_DECIMAL.fullmatch(timestamp) or not SIGNATURE_HEX.fullmatch(signature):
            return False
        if abs(time() - int(timestamp)) > 300:
            return False
        try:
            # Discord signs the original body with the timestamp prepended.
            self.verify_key.verify(timestamp.encode("ascii") + body, bytes.fromhex(signature))
        except BadSignatureError:
            return False
        return True

    def allows_channel(self, guild_id: str, payload: dict) -> bool:
        channel_id = self.guild_channels[guild_id]
        if channel_id is None:
            return True
        channel = payload.get("channel") or {}
        return channel_id in (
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
    # Replace the preview's old embed, controls and image when switching views.
    payload = {
        "content": None,
        "embeds": [],
        "components": [],
        "attachments": [],
        **message,
        "allowed_mentions": NO_MENTIONS,
    }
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
