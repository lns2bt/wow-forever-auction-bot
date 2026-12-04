import os
from dataclasses import dataclass
from time import time
from urllib.parse import urlsplit

import aiohttp

WINDOWS = {1800: "30m", 3600: "1h", 14400: "4h", 86400: "24h"}
MAX_REQUESTS = 100
DEFAULT_AH_LIMIT = 6
DEFAULT_SERVER_LIMIT = 2
DEFAULT_WINDOW = 3600

# Keep accepted timestamps for the longest supported window so changing a limit
# or window never resets usage. Discord redeliveries use the same interaction ID.
CHECK_ACCESS = """
local cfg = redis.call('HMGET', KEYS[1], 'channel', 'outside', 'exempt_role',
    'ah_limit', 'ah_window', 'server_limit', 'server_window')
local ah_channel = cfg[1] or ARGV[1]
local in_ah = ah_channel ~= '' and (ah_channel == ARGV[2] or ah_channel == ARGV[3])
local outside = cfg[2] or ARGV[4]
if not in_ah and outside == 'off' then
    return {'off', ah_channel, 0, 0, 0}
end
local scope = in_ah and 'ah' or 'server'
local key = in_ah and KEYS[2] or KEYS[3]
local limit = tonumber((in_ah and (cfg[4] or ARGV[10])) or cfg[6] or ARGV[11])
local window = tonumber((in_ah and (cfg[5] or ARGV[12])) or cfg[7] or ARGV[12])
local exempt_role = cfg[3]
if ARGV[5] == '' or ARGV[6] == '1' or
   (exempt_role and string.find(ARGV[7], ',' .. exempt_role .. ',', 1, true)) then
    return {scope, ah_channel, limit, window, 0}
end
local now = tonumber(ARGV[8])
local cutoff = '(' .. (now - window * 1000)
local retention = tonumber(ARGV[9])
redis.call('ZREMRANGEBYSCORE', key, '-inf', now - retention)
if not redis.call('ZSCORE', key, ARGV[5]) then
    local count = redis.call('ZCOUNT', key, cutoff, '+inf')
    if count >= limit then
        local next = redis.call('ZRANGEBYSCORE', key, cutoff, '+inf', 'WITHSCORES',
            'LIMIT', count - limit, 1)
        return {scope, ah_channel, limit, window, math.ceil((tonumber(next[2]) + window * 1000) / 1000)}
    end
    redis.call('ZADD', key, now, ARGV[5])
    redis.call('PEXPIRE', key, retention)
end
return {scope, ah_channel, limit, window, 0}
"""


class StoreUnavailable(Exception):
    pass


@dataclass(frozen=True)
class Access:
    scope: str
    channel: str
    limit: int
    window: int
    retry_at: int


def defaults(channel: str | None) -> dict[str, str]:
    return {
        "channel": channel or "",
        "outside": "off" if channel else "private",
        "exempt_role": "",
        "ah_limit": str(DEFAULT_AH_LIMIT),
        "ah_window": str(DEFAULT_WINDOW),
        "server_limit": str(DEFAULT_SERVER_LIMIT),
        "server_window": str(DEFAULT_WINDOW),
    }


class AdminStore:
    def __init__(self, session: aiohttp.ClientSession, url: str, token: str, application_id: str):
        self.session = session
        self.url = url
        self.headers = {"Authorization": f"Bearer {token}"}
        self.application_id = application_id

    @classmethod
    def from_env(cls, session: aiohttp.ClientSession, application_id: str) -> "AdminStore | None":
        url = os.getenv("UPSTASH_REDIS_REST_URL", "").strip()
        token = os.getenv("UPSTASH_REDIS_REST_TOKEN", "").strip()
        if not url and not token:
            url = os.getenv("KV_REST_API_URL", "").strip()
            token = os.getenv("KV_REST_API_TOKEN", "").strip()
        if not url and not token:
            return None
        if not url or not token or urlsplit(url).scheme != "https" or not urlsplit(url).hostname:
            raise ValueError("Configure both the Redis HTTPS REST URL and its write token.")
        return cls(session, url, token, application_id)

    def guild_key(self, guild: str) -> str:
        return f"wow-ah:{{{self.application_id}:{guild}}}:v1"

    async def command(self, *args):
        try:
            async with self.session.post(
                self.url,
                json=args,
                headers=self.headers,
                timeout=aiohttp.ClientTimeout(total=0.9),
                allow_redirects=False,
            ) as response:
                if response.status != 200:
                    raise StoreUnavailable(f"Redis HTTP {response.status}")
                result = await response.json()
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            raise StoreUnavailable(type(exc).__name__) from exc
        if not isinstance(result, dict) or "result" not in result:
            raise StoreUnavailable("Redis returned an invalid result")
        return result["result"]

    async def settings(self, guild: str, channel: str | None) -> dict[str, str]:
        fields = defaults(channel)
        values = await self.command("HMGET", f"{self.guild_key(guild)}:settings", *fields)
        if not isinstance(values, list) or len(values) != len(fields):
            raise StoreUnavailable("Redis returned invalid settings")
        return {
            key: default if value is None else str(value)
            for (key, default), value in zip(fields.items(), values, strict=True)
        }

    async def update(self, guild: str, changes: dict[str, str]) -> None:
        fields = [part for field in changes.items() for part in field]
        await self.command("HSET", f"{self.guild_key(guild)}:settings", *fields)

    async def access(
        self,
        guild: str,
        fallback_channel: str | None,
        payload: dict,
        *,
        consume: bool,
        manager: bool,
    ) -> Access:
        member = payload.get("member") or {}
        user = (member.get("user") or payload.get("user") or {}).get("id")
        interaction_id = payload.get("id")
        if consume and (not user or not interaction_id):
            raise StoreUnavailable("Missing Discord member or interaction ID")
        channel = payload.get("channel") or {}
        root = self.guild_key(guild)
        fallback = defaults(fallback_channel)
        result = await self.command(
            "EVAL",
            CHECK_ACCESS,
            3,
            f"{root}:settings",
            f"{root}:usage:{user}:ah",
            f"{root}:usage:{user}:server",
            fallback["channel"],
            payload.get("channel_id") or channel.get("id", ""),
            channel.get("parent_id") or "",
            fallback["outside"],
            interaction_id if consume else "",
            "1" if manager else "0",
            f",{','.join(member.get('roles') or [])},",
            int(time() * 1000),
            max(WINDOWS) * 1000,
            fallback["ah_limit"],
            fallback["server_limit"],
            fallback["server_window"],
        )
        if not isinstance(result, list) or len(result) != 5:
            raise StoreUnavailable("Redis returned an invalid quota result")
        scope, channel_id, limit, window, retry_at = result
        if scope == "off":
            return Access(scope, channel_id, 0, 0, 0)
        if (
            scope not in ("ah", "server")
            or type(limit) is not int
            or type(window) is not int
            or window not in WINDOWS
            or type(retry_at) is not int
        ):
            raise StoreUnavailable("Redis returned invalid quota settings")
        return Access(scope, channel_id, limit, window, retry_at)
