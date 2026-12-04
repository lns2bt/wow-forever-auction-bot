import asyncio
from math import ceil
from time import time
from weakref import WeakValueDictionary

from cachetools import TTLCache
from vercel.cache import AsyncRuntimeCache, RuntimeCacheError

PRICE_LIMIT = 6
WINDOW_SECONDS = 3600


class PriceQuota:
    def __init__(self, shared_cache: AsyncRuntimeCache | None = None):
        self._shared_cache = shared_cache
        self._local = TTLCache(maxsize=4096, ttl=WINDOW_SECONDS)
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    async def consume(
        self, application: str, guild: str, member: str, interaction: str
    ) -> int | None:
        """Record a /price lookup, or return the Unix timestamp of the next slot."""
        key = f"price-quota:v1:{application}:{guild}:{member}"
        # Runtime Cache has no atomic read-modify-write. Serialize requests for
        # the same member in this process and share their history across instances.
        async with asyncio.timeout(1.2), self._locks.setdefault(key, asyncio.Lock()):
            history = self._local.get(key, {})
            if self._shared_cache is not None:
                shared = await self._shared_cache.get(key)
                if shared is not None:
                    if not isinstance(shared, dict):
                        raise RuntimeCacheError("Invalid price quota entry.")
                    history = history | shared

            now = time()
            recent = {
                id_: timestamp
                for id_, timestamp in history.items()
                if timestamp > now - WINDOW_SECONDS
            }
            self._local[key] = recent
            if interaction in recent:
                return None
            if len(recent) >= PRICE_LIMIT:
                return ceil(sorted(recent.values())[-PRICE_LIMIT] + WINDOW_SECONDS)

            updated = {**recent, interaction: now}
            if self._shared_cache is not None:
                await self._shared_cache.set(key, updated, {"ttl": WINDOW_SECONDS})
            self._local[key] = updated
            return None
