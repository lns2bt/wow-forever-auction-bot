import asyncio
import json
from time import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient
from nacl.signing import SigningKey

import app as service
from auction_bot import quota
from auction_bot.commands import PriceRequest, pick_menu, price_controls
from auction_bot.market import ItemMatch

ENDPOINT = "/api/interactions"


@pytest.fixture
def key(monkeypatch):
    signing_key = SigningKey.generate()
    monkeypatch.setenv("DISCORD_PUBLIC_KEY", signing_key.verify_key.encode().hex())
    monkeypatch.setenv("DISCORD_APPLICATION_ID", "100")
    monkeypatch.setenv("DISCORD_GUILD_ID", "200")
    monkeypatch.setenv("DISCORD_CHANNEL_ID", "300")
    monkeypatch.delenv("DISCORD_GUILDS", raising=False)
    monkeypatch.delenv("VERCEL", raising=False)
    return signing_key


def signed(key, payload, *, age=0):
    body = json.dumps(payload).encode()
    timestamp = str(int(time()) - age)
    signature = key.sign(timestamp.encode() + body).signature.hex()
    return {
        "content": body,
        "headers": {"X-Signature-Ed25519": signature, "X-Signature-Timestamp": timestamp},
    }


def price_payload(*, channel_id="300", interaction_type=2):
    return {
        "type": interaction_type,
        "id": "400",
        "application_id": "100",
        "guild_id": "200",
        "channel_id": channel_id,
        "member": {"user": {"id": "500"}, "permissions": "0"},
        "token": "test-interaction",
        "data": {"name": "price", "options": [{"name": "item", "value": "2589"}]},
    }


def test_ping_requires_a_fresh_signature_for_the_original_body(key):
    with TestClient(service.app) as client:
        pong = client.post(ENDPOINT, **signed(key, {"type": 1}))
        assert pong.json() == {"type": 1}
        assert client.post(ENDPOINT, json={"type": 1}).status_code == 401
        assert client.post(ENDPOINT, **signed(key, {"type": 1}, age=301)).status_code == 401
        tampered = signed(key, {"type": 1})
        tampered["content"] += b"\n"
        assert client.post(ENDPOINT, **tampered).status_code == 401


def test_signature_validation_rejects_malformed_and_ambiguous_headers(key):
    ping = signed(key, {"type": 1})
    headers = ping["headers"]
    signature = headers["X-Signature-Ed25519"]
    timestamp = headers["X-Signature-Timestamp"]
    with TestClient(service.app) as client:
        for invalid in ("0" * 128, signature[2:], signature[:2] + " " + signature[2:]):
            response = client.post(
                ENDPOINT,
                content=ping["content"],
                headers={"X-Signature-Ed25519": invalid, "X-Signature-Timestamp": timestamp},
            )
            assert response.status_code == 401
        duplicate = [*headers.items(), ("X-Signature-Ed25519", "0" * 128)]
        assert client.post(ENDPOINT, content=ping["content"], headers=duplicate).status_code == 401


def test_channel_restriction_after_signature_verification(key):
    with TestClient(service.app) as client:
        reply = client.post(ENDPOINT, **signed(key, price_payload(channel_id="999"))).json()
        assert reply["type"] == 4
        assert reply["data"]["flags"] == 64
        assert "<#300>" in reply["data"]["content"]


def test_autocomplete_replies_with_ids_and_allows_threads(key):
    payload = price_payload(channel_id="301", interaction_type=4)
    payload["channel"] = {"id": "301", "parent_id": "300"}
    payload["data"]["options"] = [{"name": "item", "value": "linen", "focused": True}]
    with TestClient(service.app) as client:
        search = AsyncMock(return_value=[ItemMatch(2589, "Linen Cloth")])
        service.app.state.market = SimpleNamespace(search=search)
        reply = client.post(ENDPOINT, **signed(key, payload)).json()
    assert reply == {
        "type": 8,
        "data": {"choices": [{"name": "Linen Cloth (2589)", "value": "2589"}]},
    }
    search.assert_awaited_once_with("linen")


def test_cold_autocomplete_warms_catalog_after_returning_no_choices(key, monkeypatch):
    payload = price_payload(interaction_type=4)
    payload["data"]["options"][0]["focused"] = True
    with TestClient(service.app) as client:
        monkeypatch.setattr(service, "CATALOG_DEADLINE", 0.1)
        warm_catalog = AsyncMock()
        search = AsyncMock(side_effect=TimeoutError)
        service.app.state.market = SimpleNamespace(search=search, warm_catalog=warm_catalog)
        reply = client.post(ENDPOINT, **signed(key, payload)).json()
    assert reply == {"type": 8, "data": {"choices": []}}
    warm_catalog.assert_awaited_once()


@pytest.mark.parametrize("private", [False, True])
def test_ack_is_sent_before_price_work(key, monkeypatch, private):
    payload = price_payload(channel_id="301")
    payload["channel"] = {"id": "301", "parent_id": "300"}
    payload["data"]["options"] += [
        {"name": "private", "value": private},
        {"name": "quantity", "value": 20},
        {"name": "view", "value": "summary"},
    ]
    events = []

    async def complete(request, market, session, config, token, context):
        events.append("price")
        assert context.owner == "500" and context.quota.remaining == 5
        assert request.item_id == 2589 and request.quantity == 20
        assert request.view == "summary" and request.private is private
        assert config.application_id == "100" and token == "test-interaction"

    async def observable_app(scope, receive, send):
        async def record(message):
            if message["type"] == "http.response.body":
                events.append("ack")
            await send(message)

        await service.app(scope, receive, record)

    async def call():
        async with (
            service.lifespan(service.app),
            httpx.AsyncClient(
                base_url="http://test.local", transport=httpx.ASGITransport(app=observable_app)
            ) as client,
        ):
            return await client.post(ENDPOINT, **signed(key, payload))

    monkeypatch.setattr(service, "complete_price", complete)
    response = asyncio.run(call())
    assert response.json() == {"type": 5, "data": {"flags": 64 if private else 0}}
    assert events == ["ack", "price"]


def test_explore_opens_a_private_preview_without_editing_the_shared_reply(key, monkeypatch):
    source = price_controls(2589, PriceRequest("Linen Cloth", 168, 20, "summary", False))
    button_id = source[0]["components"][0]["custom_id"]
    payload = price_payload(interaction_type=3)
    payload["data"] = {"component_type": 2, "custom_id": button_id}
    payload["message"] = {"id": "public-message", "flags": 0}
    complete = AsyncMock()
    monkeypatch.setattr(service, "complete_price", complete)

    with TestClient(service.app) as client:
        reply = client.post(ENDPOINT, **signed(key, payload)).json()
    assert reply == {"type": 5, "data": {"flags": 64}}
    request, *_, token, context = complete.await_args.args
    assert context.quota is None
    assert request == PriceRequest("2589", 168, 20, "chart", True)
    assert token == "test-interaction"


@pytest.mark.parametrize(
    ("selection", "period", "view"), [("24h", 24, "chart"), ("details", 168, "details")]
)
def test_private_preview_updates_the_same_message(key, monkeypatch, selection, period, view):
    source = price_controls(2589, PriceRequest("2589", 168, 20, "chart", True))
    menu = source[0]["components"][0]
    payload = price_payload(interaction_type=3)
    payload["data"] = {
        "component_type": 3,
        "custom_id": menu["custom_id"],
        "values": [selection],
    }
    payload["message"] = {"id": "private-message", "flags": 64 | 128}
    complete = AsyncMock()
    monkeypatch.setattr(service, "complete_price", complete)

    with TestClient(service.app) as client:
        reply = client.post(ENDPOINT, **signed(key, payload)).json()
    assert reply == {"type": 6}
    request, *_, token, context = complete.await_args.args
    assert context.quota is None
    assert request == PriceRequest("2589", period, 20, view, True)
    assert token == "test-interaction"


@pytest.mark.parametrize(
    ("channel_id", "custom_id", "expected"),
    [
        ("999", "price:v1:2589:168:0:details", "<#300>"),
        ("300", "price:v1:2589:999:0:chart", "Run `/price` again."),
        ("300", "price:v1:2589:168:0:summary", "Run `/price` again."),
    ],
)
def test_price_buttons_validate_context_and_input(
    key, monkeypatch, channel_id, custom_id, expected
):
    payload = price_payload(interaction_type=3, channel_id=channel_id)
    payload["data"] = {"component_type": 2, "custom_id": custom_id}
    complete = AsyncMock()
    monkeypatch.setattr(service, "complete_price", complete)

    with TestClient(service.app) as client:
        reply = client.post(ENDPOINT, **signed(key, payload)).json()
    assert reply["type"] == 4 and reply["data"]["flags"] == 64
    assert expected in reply["data"]["content"]
    complete.assert_not_awaited()


def test_old_public_detail_button_still_opens_a_private_preview(key, monkeypatch):
    payload = price_payload(interaction_type=3)
    payload["data"] = {"component_type": 2, "custom_id": "price:v1:2589:168:0:details"}
    payload["message"] = {"flags": 0}
    complete = AsyncMock()
    monkeypatch.setattr(service, "complete_price", complete)

    with TestClient(service.app) as client:
        reply = client.post(ENDPOINT, **signed(key, payload)).json()
    assert reply == {"type": 5, "data": {"flags": 64}}
    assert complete.await_args.args[0].view == "details"


def test_price_quota_is_shared_across_channels_but_not_members_or_servers(key, monkeypatch):
    monkeypatch.setenv("DISCORD_GUILDS", '{"200":null,"201":null}')
    now = 10_000
    monkeypatch.setattr(quota, "time", lambda: now)
    complete = AsyncMock()
    monkeypatch.setattr(service, "complete_price", complete)

    with TestClient(service.app) as client:

        def submit(payload):
            return client.post(ENDPOINT, **signed(key, payload)).json()

        payload = price_payload()
        for request_id in range(400, 406):
            payload["id"] = str(request_id)
            assert submit(payload) == {"type": 5, "data": {"flags": 0}}
        assert submit(payload)["type"] == 5  # A redelivery doesn't use a new slot.
        payload["id"] = "406"
        payload["channel_id"] = "301"
        reply = submit(payload)
        assert reply["type"] == 4 and reply["data"]["flags"] == 64
        assert "\n-# Next lookup <t:13600:R> · 6 per hour" in reply["data"]["content"]
        assert complete.await_count == 7

        autocomplete = price_payload(interaction_type=4)
        assert submit(autocomplete)["type"] == 8
        explore = price_payload(interaction_type=3)
        explore["data"] = {"component_type": 2, "custom_id": "price:v1:2589:168:0:details"}
        assert submit(explore) == {"type": 5, "data": {"flags": 64}}

        assert submit({**payload, "guild_id": "999"})["type"] == 4
        assert submit({**payload, "guild_id": "201"})["type"] == 5
        assert submit({**payload, "member": {"user": {"id": "501"}}})["type"] == 5

        now += 3599
        assert submit(payload)["type"] == 4
        now += 1
        assert submit(payload)["type"] == 5


def test_price_quota_checks_concurrent_requests_and_shares_history(monkeypatch):
    monkeypatch.setattr(quota, "time", lambda: 10_000)
    entries = {}

    async def get(key):
        await asyncio.sleep(0)
        return entries.get(key)

    async def set_entry(key, value, options):
        assert options == {"ttl": 3600}
        await asyncio.sleep(0)
        entries[key] = value.copy()

    async def check():
        cache = SimpleNamespace(get=get, set=set_entry)
        first = quota.PriceQuota(cache)
        result = await asyncio.gather(
            *(first.consume("100", "200", "500", str(id_)) for id_ in range(400, 410))
        )
        admitted = [status.remaining for ok, status in result if ok]
        assert admitted == [5, 4, 3, 2, 1, 0]
        assert result[-1] == (False, quota.QuotaStatus(0, 13_600))
        second = quota.PriceQuota(cache)
        assert await second.consume("100", "200", "500", "410") == (
            False,
            quota.QuotaStatus(0, 13_600),
        )

    asyncio.run(check())


def pick_payload(custom_id, *, member="500", value="12360"):
    payload = price_payload(interaction_type=3)
    payload["member"] = {"user": {"id": member}}
    payload["data"] = {"component_type": 3, "custom_id": custom_id, "values": [value]}
    payload["message"] = {"id": "public-message", "flags": 0}
    return payload


def test_item_menu_updates_the_same_message_only_for_its_owner(key, monkeypatch):
    menu = pick_menu(
        "500",
        PriceRequest("arcanite", 24, 20, "summary", False),
        [ItemMatch(12360, "Arcanite Bar"), ItemMatch(12359, "Thorium Bar")],
        "Choose an item",
    )[0]["components"][0]
    assert menu["custom_id"] == "pick:v1:500:24:20:summary:0"
    assert [option["value"] for option in menu["options"]] == ["12360", "12359"]
    complete = AsyncMock()
    monkeypatch.setattr(service, "complete_price", complete)

    with TestClient(service.app) as client:
        reply = client.post(ENDPOINT, **signed(key, pick_payload(menu["custom_id"]))).json()
        assert reply == {"type": 6}
        request, *_, context = complete.await_args.args
        assert request == PriceRequest("12360", 24, 20, "summary", False)
        assert context.owner == "500" and context.quota is None

        stranger = pick_payload(menu["custom_id"], member="501")
        stranger["locale"] = "de"
        reply = client.post(ENDPOINT, **signed(key, stranger)).json()
        assert reply["type"] == 4 and reply["data"]["flags"] == 64
        assert reply["data"]["content"].endswith(
            "\n-# Nur wer `/price` ausgeführt hat, kann hier wählen."
        )
        assert complete.await_count == 1

        forged = pick_payload("pick:v1:500:24:20:summary:0", value="not-an-id")
        reply = client.post(ENDPOINT, **signed(key, forged)).json()
        assert reply["type"] == 4 and "Run `/price` again." in reply["data"]["content"]
        assert complete.await_count == 1


def test_wrong_channel_jokes_but_still_names_the_channel_in_the_users_language(key):
    payload = price_payload(channel_id="999")
    payload["locale"] = "de"
    with TestClient(service.app) as client:
        reply = client.post(ENDPOINT, **signed(key, payload)).json()
    assert reply["data"]["content"].endswith("\n-# Nutze `/price` in <#300>.")
