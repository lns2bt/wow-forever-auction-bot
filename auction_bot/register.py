import asyncio
import os

import aiohttp

from .commands import PRICE_COMMAND
from .discord_http import API, discord_id


async def main() -> None:
    token = os.getenv("DISCORD_TOKEN", "").strip()
    if not token:
        raise SystemExit("Set DISCORD_TOKEN for command registration.")
    application_id = discord_id("DISCORD_APPLICATION_ID")
    guild_id = discord_id("DISCORD_GUILD_ID")
    url = f"{API}/applications/{application_id}/guilds/{guild_id}/commands"
    async with (
        aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session,
        session.post(
            url, json=PRICE_COMMAND, headers={"Authorization": f"Bot {token}"}
        ) as response,
    ):
        if not response.ok:
            raise SystemExit(
                f"Could not register /price (HTTP {response.status}): {await response.text()}"
            )
    print(f"Registered /price in guild {guild_id}.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
