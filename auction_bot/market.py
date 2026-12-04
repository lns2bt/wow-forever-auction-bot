import asyncio
import logging
from contextlib import suppress
from dataclasses import dataclass
from time import time

import aiohttp
from cachetools import TTLCache
from vercel.cache import AsyncRuntimeCache, RuntimeCacheError

MARKET_KEY = "eu-2-113"
MARKET_NAME = "EU Horde PvP"
ORIGIN = "https://auctionhouse.tk.gg"
HOUR_MS = 3_600_000
PERIODS = {24: "24h", 168: "7d", 336: "14d", 720: "30d"}
DEFAULT_PERIOD = 168
MAX_ITEM_ID = 2**32 - 1
CATALOG_PATH = f"/api/m/{MARKET_KEY}"
CACHE_SECONDS = 3600

log = logging.getLogger(__name__)


class MarketError(Exception):
    pass


@dataclass(frozen=True)
class ItemMatch:
    id: int
    name: str


@dataclass(frozen=True)
class ItemHistory:
    item: dict
    snapshot: int
    points: list[tuple[int, int | None]]
    ask: int | None
    listed: int | None
    book: list[tuple[int, int]] | None
    more_price_levels: bool


def search_key(name: str) -> str:
    return " ".join(name.casefold().split())


def format_price(copper: int) -> str:
    gold, remainder = divmod(copper, 10_000)
    silver, copper = divmod(remainder, 100)
    coins = (f"{amount:,}{unit}" for amount, unit in zip((gold, silver, copper), "gsc") if amount)
    return " ".join(coins) or "0c"


class MarketClient:
    def __init__(
        self, session: aiohttp.ClientSession, shared_cache: AsyncRuntimeCache | None = None
    ):
        self._session = session
        self._shared_cache = shared_cache
        self._cache = TTLCache(maxsize=128, ttl=CACHE_SECONDS)
        self._pending: dict[str, asyncio.Task] = {}
        self._download_slot = asyncio.Semaphore(1)

    async def warm_catalog(self) -> None:
        with suppress(MarketError):
            await self._get(CATALOG_PATH)

    async def search(self, query: str) -> list[ItemMatch]:
        needle = search_key(query)
        if not needle:
            return []

        catalog = (await self._get(CATALOG_PATH))["items"]
        if needle.isascii() and needle.isdecimal():
            item_id = int(needle)
            return [ItemMatch(id_, name) for _, id_, name in catalog if id_ == item_id]

        exact, prefix, partial = [], [], []
        for key, item_id, name in catalog:
            if needle == key:
                exact.append(ItemMatch(item_id, name))
            elif key.startswith(needle):
                prefix.append(ItemMatch(item_id, name))
            elif needle in key:
                partial.append(ItemMatch(item_id, name))
        return exact + prefix + partial

    async def history(self, item_id: int) -> ItemHistory | None:
        # Reuse the same hourly history for all supported period choices.
        path = f"{CATALOG_PATH}/item/{item_id}?hours={max(PERIODS)}"
        data = await self._get(path)
        if data is None:
            return None
        try:
            return self._parse_history(data)
        except (ValueError, LookupError, TypeError) as exc:
            log.warning("Invalid item history for %s", item_id)
            raise MarketError("Auction House returned an invalid item history.") from exc

    async def _get(self, path: str) -> dict | None:
        entry = self._cache.get(path)
        if entry is not None and entry["expires"] > time():
            return entry["data"]

        task = self._pending.get(path)
        if task is None:
            task = asyncio.create_task(self._load(path))
            self._pending[path] = task
            task.add_done_callback(lambda completed: self._finish(path, completed))
        # An autocomplete deadline must not cancel a shared download.
        return await asyncio.shield(task)

    def _finish(self, path: str, task: asyncio.Task) -> None:
        self._pending.pop(path, None)
        if not task.cancelled():
            task.exception()

    async def _load(self, path: str) -> dict | None:
        cache = self._shared_cache
        if cache is not None:
            try:
                async with asyncio.timeout(0.5):
                    entry = await cache.get(path)
                if isinstance(entry, dict) and entry["expires"] > time():
                    self._cache[path] = entry
                    return entry["data"]
            except (RuntimeCacheError, TimeoutError, LookupError, TypeError) as exc:
                log.debug("Shared cache read failed: %s", type(exc).__name__)

        data = await self._download(path)
        entry = {"expires": time() + CACHE_SECONDS, "data": data}
        self._cache[path] = entry
        if cache is not None:
            try:
                async with asyncio.timeout(0.5):
                    await cache.set(path, entry, {"ttl": CACHE_SECONDS})
            except (RuntimeCacheError, TimeoutError, ValueError, TypeError) as exc:
                log.debug("Shared cache write failed: %s", type(exc).__name__)
        return data

    async def _download(self, path: str) -> dict | None:
        try:
            async with (
                asyncio.timeout(9),
                self._download_slot,
                self._session.get(ORIGIN + path) as response,
            ):
                if response.status == 404 and path != CATALOG_PATH:
                    return None
                response.raise_for_status()
                data = await response.json()
                if not isinstance(data, dict):
                    raise TypeError("Expected a JSON object")
                if path == CATALOG_PATH:
                    return self._compact_catalog(data)
                return data
        except (
            aiohttp.ClientError,
            TimeoutError,
            ValueError,
            LookupError,
            TypeError,
        ) as exc:
            log.warning("Auction House request failed for %s: %s", path, exc)
            raise MarketError("Auction House data is unavailable.") from exc

    @staticmethod
    def _compact_catalog(data: dict) -> dict:
        items = sorted(
            (search_key(item["name"]), item["id"], item["name"])
            for item in data["items"]
            if item["name"]
        )
        return {"items": items}

    @staticmethod
    def _parse_history(data: dict) -> ItemHistory:
        snapshot = data["house"]["snapshot"]
        series = data["series"]
        points = list(zip(series["t"], series["ask"], strict=True))
        if not snapshot:
            raise ValueError("Missing market snapshot timestamp.")

        book = (
            [(price, units) for price, units, _ in data["book"]]
            if data["bookT"] == snapshot
            else None
        )
        if points and points[-1][0] == snapshot:
            ask = points[-1][1]
            listed = series["listed"][-1]
        elif book is not None:
            ask = book[0][0] if book else None
            listed = None if book else 0
        else:
            ask, listed = None, None

        return ItemHistory(data["item"], snapshot, points, ask, listed, book, data["bookMore"] > 0)
