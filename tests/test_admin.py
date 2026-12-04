import asyncio

import fakeredis
import pytest

import auction_bot.admin_store as storage
from auction_bot.admin import admin_changes
from auction_bot.admin_store import AdminStore


class TestRedisStore(AdminStore):
    __test__ = False

    def __init__(self, client):
        self.client = client
        self.application_id = "100"

    async def command(self, *args):
        return await self.client.execute_command(*args)


def interaction(number, *, member="1", channel="300", parent=None, roles=None):
    return {
        "id": str(number),
        "channel_id": channel,
        "channel": {"parent_id": parent},
        "member": {"user": {"id": member}, "roles": roles or []},
    }


def test_redis_quotas_are_atomic_isolated_and_idempotent(monkeypatch):
    monkeypatch.setattr(storage, "time", lambda: 10_000)

    async def check():
        server = fakeredis.FakeServer()
        async with (
            fakeredis.FakeAsyncRedis(server=server, decode_responses=True) as first,
            fakeredis.FakeAsyncRedis(server=server, decode_responses=True) as second,
        ):
            stores = [TestRedisStore(first), TestRedisStore(second)]
            store = stores[0]
            await store.update("200", {"channel": "300", "ah_limit": "2"})

            results = await asyncio.gather(
                *(
                    stores[number % 2].access(
                        "200", None, interaction(number), consume=True, manager=False
                    )
                    for number in range(10)
                )
            )
            assert sum(not access.retry_at for access in results) == 2
            assert {access.retry_at for access in results if access.retry_at} == {13_600}
            used = next(number for number, access in enumerate(results) if not access.retry_at)
            retry = await stores[1].access(
                "200", None, interaction(used), consume=True, manager=False
            )
            assert retry.retry_at == 0

            for guild, member, channel, scope in [
                ("200", "1", "301", "server"),
                ("200", "2", "300", "ah"),
                ("201", "1", "300", "server"),
            ]:
                access = await store.access(
                    guild,
                    None,
                    interaction(41, member=member, channel=channel),
                    consume=True,
                    manager=False,
                )
                assert access.scope == scope and access.retry_at == 0

    asyncio.run(check())


def test_window_changes_keep_history_and_shrinking_a_quota_reports_the_right_time(monkeypatch):
    now = 100_000
    monkeypatch.setattr(storage, "time", lambda: now)

    async def check():
        nonlocal now
        async with fakeredis.FakeAsyncRedis(decode_responses=True) as client:
            store = TestRedisStore(client)
            await store.update("200", {"server_limit": "3", "server_window": "1800"})
            for number in range(3):
                result = await store.access(
                    "200", None, interaction(number), consume=True, manager=False
                )
                assert not result.retry_at
                now += 60

            await store.update("200", {"server_limit": "1", "server_window": "14400"})
            now += 1800
            result = await store.access("200", None, interaction(8), consume=True, manager=False)
            assert result.retry_at == 100_120 + 14_400
            now = result.retry_at
            assert not (
                await store.access("200", None, interaction(8), consume=True, manager=False)
            ).retry_at

    asyncio.run(check())


def test_admin_settings_persist_and_channel_modes_apply_to_threads_and_exempt_members():
    async def check():
        async with fakeredis.FakeAsyncRedis(decode_responses=True) as client:
            store = TestRedisStore(client)
            assert (await store.settings("200", "300"))["outside"] == "off"
            for action, options, resolved in [
                ("channel", {"channel": "400"}, {"channels": {"400": {"type": 15}}}),
                ("limit", {"scope": "ah", "requests": 1}, {}),
                ("exempt", {"role": "50"}, {"roles": {"50": {}}}),
            ]:
                changes, _ = admin_changes(action, options, resolved, "200")
                await store.update("200", changes)

            for number, manager, roles in [(1, False, []), (2, True, []), (3, False, ["50"])]:
                allowed = await store.access(
                    "200",
                    "300",
                    interaction(number, parent="400", roles=roles),
                    consume=True,
                    manager=manager,
                )
                assert allowed.scope == "ah" and not allowed.retry_at

            preview = await store.access(
                "200", "300", interaction(4, parent="400"), consume=False, manager=False
            )
            blocked = await store.access(
                "200", "300", interaction(5, parent="400"), consume=True, manager=False
            )
            assert not preview.retry_at and blocked.retry_at
            outside = await store.access("200", "300", interaction(6), consume=True, manager=True)
            assert outside.scope == "off"
            settings = await store.settings("200", "300")
            assert settings["channel"] == "400" and settings["server_limit"] == "2"
            assert settings["exempt_role"] == "50"

    asyncio.run(check())


@pytest.mark.parametrize(
    ("action", "options", "resolved"),
    [
        ("exempt", {"role": "200"}, {"roles": {"200": {}}}),
        ("channel", {"channel": "400"}, {"channels": {"400": {"type": 2}}}),
        ("limit", {"scope": "ah"}, {}),
        ("limit", {"scope": "server", "period": 60}, {}),
        ("limit", {"scope": "server", "requests": 0}, {}),
    ],
)
def test_invalid_admin_settings_are_rejected(action, options, resolved):
    with pytest.raises(ValueError):
        admin_changes(action, options, resolved, "200")
