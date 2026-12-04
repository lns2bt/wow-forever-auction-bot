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
from auction_bot.admin_store import Access, StoreUnavailable, defaults
from auction_bot.commands import PriceRequest, price_controls
from auction_bot.discord_http import configured_guilds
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
    for setting in (
        "UPSTASH_REDIS_REST_URL",
        "UPSTASH_REDIS_REST_TOKEN",
        "KV_REST_API_URL",
        "KV_REST_API_TOKEN",
    ):
        monkeypatch.delenv(setting, raising=False)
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
        "application_id": "100",
        "guild_id": "200",
        "channel_id": channel_id,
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


@pytest.mark.parametrize(
    "value",
    ["{}", "[]", "invalid", '{"200": 300}', '{"200": "*"}', '{"bad": null}'],
)
def test_invalid_multi_server_config_does_not_fall_back_to_legacy_settings(key, monkeypatch, value):
    monkeypatch.setenv("DISCORD_GUILDS", value)
    with pytest.raises(ValueError, match="DISCORD_GUILDS"):
        configured_guilds()


def test_multiple_servers_have_independent_channel_restrictions(key, monkeypatch):
    monkeypatch.setenv("DISCORD_GUILDS", '{"201":null,"202":"302"}')
    complete = AsyncMock()
    monkeypatch.setattr(service, "complete_price", complete)

    with TestClient(service.app) as client:
        unrestricted = price_payload(channel_id="999")
        unrestricted["guild_id"] = "201"
        assert client.post(ENDPOINT, **signed(key, unrestricted)).json()["type"] == 5

        restricted = {**unrestricted, "guild_id": "202"}
        reply = client.post(ENDPOINT, **signed(key, restricted)).json()
        assert reply["type"] == 4 and "<#302>" in reply["data"]["content"]

        thread = {**restricted, "channel": {"id": "999", "parent_id": "302"}}
        assert client.post(ENDPOINT, **signed(key, thread)).json()["type"] == 5

        legacy = price_payload()
        reply = client.post(ENDPOINT, **signed(key, legacy)).json()
        assert reply["type"] == 4 and "not enabled" in reply["data"]["content"]

    assert complete.await_count == 2


def test_autocomplete_and_buttons_use_the_same_server_rules(key, monkeypatch):
    monkeypatch.setenv("DISCORD_GUILDS", '{"200":"300","201":"301"}')
    search = AsyncMock(return_value=[ItemMatch(2589, "Linen Cloth")])
    complete = AsyncMock()
    monkeypatch.setattr(service, "complete_price", complete)

    with TestClient(service.app) as client:
        service.app.state.market = SimpleNamespace(search=search)
        autocomplete = price_payload(channel_id="301", interaction_type=4)
        autocomplete["guild_id"] = "201"
        autocomplete["data"]["options"][0]["focused"] = True
        allowed = client.post(ENDPOINT, **signed(key, autocomplete)).json()
        assert allowed["data"]["choices"][0]["value"] == "2589"

        foreign_channel = {**autocomplete, "guild_id": "200"}
        assert client.post(ENDPOINT, **signed(key, foreign_channel)).json()["data"]["choices"] == []

        button = {
            **autocomplete,
            "type": 3,
            "data": {"component_type": 2, "custom_id": "price:v1:2589:168:0:chart"},
            "message": {"flags": 0},
        }
        assert client.post(ENDPOINT, **signed(key, button)).json() == {
            "type": 5,
            "data": {"flags": 64},
        }
        disabled = {**button, "guild_id": "999"}
        assert client.post(ENDPOINT, **signed(key, disabled)).json()["type"] == 4

    search.assert_awaited_once()
    complete.assert_awaited_once()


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

    async def complete(request, market, session, config, token):
        events.append("price")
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
    request, _, _, _, token = complete.await_args.args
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
    request, _, _, _, token = complete.await_args.args
    assert request == PriceRequest("2589", period, 20, view, True)
    assert token == "test-interaction"


@pytest.mark.parametrize(
    ("channel_id", "custom_id", "expected"),
    [
        ("999", "price:v1:2589:168:0:details", "<#300>"),
        ("300", "price:v1:2589:999:0:chart", "control is unavailable"),
        ("300", "price:v1:2589:168:0:summary", "control is unavailable"),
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


def test_admin_writes_require_manage_server_even_when_the_bot_is_installed(key):
    payload = price_payload(channel_id="999")
    payload["data"] = {
        "name": "ah-admin",
        "options": [
            {
                "name": "limit",
                "options": [
                    {"name": "scope", "value": "server"},
                    {"name": "period", "value": 14400},
                ],
            },
        ],
    }
    payload["member"] = {"permissions": "0"}
    store = SimpleNamespace(update=AsyncMock(), settings=AsyncMock(return_value=defaults("300")))

    with TestClient(service.app) as client:
        service.app.state.admin_store = store
        reply = client.post(ENDPOINT, **signed(key, payload)).json()
        assert reply["data"]["flags"] == 64 and "Manage Server" in reply["data"]["content"]
        store.update.assert_not_awaited()

        payload["member"]["permissions"] = "32"
        reply = client.post(ENDPOINT, **signed(key, payload)).json()
        assert reply["data"]["flags"] == 64 and "**4h**" in reply["data"]["content"]
        store.update.assert_awaited_once_with("200", {"server_window": "14400"})

        payload["data"]["options"] = [{"name": "status"}]
        reply = client.post(ENDPOINT, **signed(key, payload)).json()
        assert "AH channel: <#300>" in reply["data"]["content"]


def test_public_ah_private_outside_and_exhausted_quota(key, monkeypatch):
    complete = AsyncMock()
    monkeypatch.setattr(service, "complete_price", complete)

    with TestClient(service.app) as client:
        access = AsyncMock(return_value=Access("ah", "300", 6, 3600, 0))
        service.app.state.admin_store = SimpleNamespace(access=access)
        payload = price_payload()
        payload["member"] = {"permissions": "0"}

        reply = client.post(ENDPOINT, **signed(key, payload)).json()
        assert reply == {"type": 5, "data": {"flags": 0}}
        assert access.await_args.kwargs == {"consume": True, "manager": False}

        access.return_value = Access("server", "300", 2, 3600, 0)
        reply = client.post(ENDPOINT, **signed(key, payload)).json()
        assert reply == {"type": 5, "data": {"flags": 64}}
        assert complete.await_args.args[0].private

        complete.reset_mock()
        access.return_value = Access("server", "300", 2, 3600, 12345)
        reply = client.post(ENDPOINT, **signed(key, payload)).json()
        assert reply["data"]["flags"] == 64 and "<t:12345:R>" in reply["data"]["content"]
        complete.assert_not_awaited()

        access.side_effect = StoreUnavailable("test failure")
        reply = client.post(ENDPOINT, **signed(key, payload)).json()
        assert (
            reply["data"]["flags"] == 64 and "temporarily unavailable" in reply["data"]["content"]
        )
        complete.assert_not_awaited()
