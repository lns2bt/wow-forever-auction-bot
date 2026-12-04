import argparse
import asyncio
import os

import aiohttp

from .admin import ADMIN_COMMAND
from .commands import PRICE_COMMAND
from .discord_http import API, configured_guilds, discord_id, parse_discord_id


async def register(guild_ids: list[str]) -> None:
    token = os.getenv("DISCORD_TOKEN", "").strip()
    if not token:
        raise SystemExit("Set DISCORD_TOKEN for command registration.")
    application_id = discord_id("DISCORD_APPLICATION_ID")
    headers = {"Authorization": f"Bot {token}"}
    async with aiohttp.ClientSession(
        headers=headers, timeout=aiohttp.ClientTimeout(total=10)
    ) as session:
        for guild_id in guild_ids:
            url = f"{API}/applications/{application_id}/guilds/{guild_id}/commands"
            for command in (PRICE_COMMAND, ADMIN_COMMAND):
                name = command["name"]
                async with session.post(url, json=command) as response:
                    if not response.ok:
                        raise SystemExit(
                            f"Could not register /{name} in guild {guild_id} "
                            f"(HTTP {response.status}): {await response.text()}"
                        )
                print(f"Registered /{name} in guild {guild_id}.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Register /price and /ah-admin with Discord.")
    parser.add_argument(
        "--guild-id", help="Register in one server instead of all configured servers."
    )
    args = parser.parse_args()
    try:
        guild_ids = (
            [parse_discord_id(args.guild_id, "--guild-id")]
            if args.guild_id is not None
            else list(configured_guilds())
        )
        asyncio.run(register(guild_ids))
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
