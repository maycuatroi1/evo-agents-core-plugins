from __future__ import annotations

import json
from datetime import UTC, datetime
from functools import partial
from types import SimpleNamespace

import pytest

from tests.hub import pg

if not pg.DSN:
    pytest.skip(pg.SKIP_REASON, allow_module_level=True)

from fastapi.testclient import TestClient
from sqlalchemy import select

from evo_agents.hub.plugin import events as plugin_events
from evo_agents.hub.server.app import create_app
from evo_agents.hub.tables import core as tables
from evo_core_plugins.evo_pet import bridge, relay
from plugin_tests.fake_evo_pet import RELAY_URL, SECRET, TOKEN, FakeRelay, signed_headers
from plugin_tests.test_evo_pet import (
    CHANNELS,
    ORIGIN,
    OTHER_TOKEN,
    channel_sink,
    link_body,
    link_code,
    pet_config,
    unrestricted,
    web,
)
from tests.hub.live import sql
from tests.hub.test_chats import created, page, sent
from tests.hub.test_curator import night  # noqa: F401 (a fixture, on this module's web_client)
from tests.hub.test_runs import OTHER, OWNER, PROJECT

CHATS = ["chats:read", "chats:write"]


@pytest.fixture
def pet(monkeypatch):
    fake = FakeRelay()
    fake.sources[OTHER_TOKEN] = "src-other"
    monkeypatch.setattr(relay, "TRANSPORT", fake.transport())
    return fake


@pytest.fixture
def web_client(hub_db, tmp_path, github, pet):
    with TestClient(create_app(pet_config(hub_db, tmp_path, github)), base_url=ORIGIN) as client:
        yield client


@pytest.fixture
def hub(night, hub_db, pet):  # noqa: F811
    client, headers = night.client, night.headers
    enabled = client.post(
        f"/v1/projects/{PROJECT}/plugins/evo-pet/enable", json={"permissions": CHATS}, headers=headers["owner"]
    )
    assert enabled.status_code == 200, enabled.text
    unrestricted(hub_db)
    channel_sink(hub_db, "internal")
    owner_web, other_web = web(client, hub_db, OWNER), web(client, hub_db, OTHER)
    return SimpleNamespace(**vars(night), db=hub_db, pet=pet, owner_web=owner_web, other_web=other_web)


def link(hub, headers, token: str) -> str:
    done = hub.client.post("/v1/hooks/evo-pet/link", json=link_body(link_code(hub.client, headers), token=token))
    assert done.status_code == 201, done.text
    source = hub.pet.sources[token]
    configs = sql(hub.db, select(CHANNELS.c.config).where(CHANNELS.c.kind == relay.KIND))
    (hook,) = [config["hook"] for (config,) in configs if config["source_id"] == source]
    return hook


def bridge_to_pet(hub, headers, chat_id: int):
    return hub.client.post("/v1/me/evo-pet/bridges", json={"chat_id": chat_id}, headers=headers)


def deliver_events(client) -> dict:
    engine, config = client.app.state.engine, client.app.state.config
    return client.portal.call(partial(plugin_events.deliver, engine, config=config))


def from_owner(client, hook: str, chat: str, text: str, message_id: str):
    payload = {"id": message_id, "chat": chat, "from": "owner", "text": text, "sent_at": datetime.now(UTC).isoformat()}
    body = json.dumps(payload).encode()
    return client.post(
        f"/v1/hooks/evo-pet/webhook/{hook}", content=body, headers=signed_headers("message", body, secret=SECRET)
    )


def came(client, headers, chat_id: int, text: str) -> list[dict]:
    return [m for m in page(client, headers, chat_id)["messages"] if m["body"] == text]


def bridge_rows(db) -> list[tuple]:
    b = tables.chat_bridges
    return sql(db, select(b.c.kind, b.c.chat_id, b.c.unlinked_via).order_by(b.c.id))


def test_a_group_chat_bridges_both_ways_through_kind_evo_pet(hub):
    client, pet, headers = hub.client, hub.pet, hub.headers
    hook = link(hub, hub.owner_web, TOKEN)
    chat = created(client, headers["owner"], title="Release team", agents=[PROJECT])
    assert bridge_to_pet(hub, headers["owner"], chat["id"]).status_code == 403
    made = bridge_to_pet(hub, hub.owner_web, chat["id"])
    assert made.status_code == 201, made.text
    bridged = made.json()
    assert bridge_rows(hub.db) == [(relay.KIND, chat["id"], None)]
    (opened,) = pet.messages
    assert opened["chat"] == bridged["chat"] and opened["id"] == f"hub-bridge-{bridged['bridge_id']}"
    assert f"{ORIGIN}/chats/{chat['id']}" in opened["text"] and RELAY_URL not in opened["text"]

    said = sent(client, headers["owner"], chat["id"], "ship the release tonight")
    deliver_events(client)
    out = pet.messages[-1]
    assert out["chat"] == bridged["chat"] and out["from"] == "source" and out["id"] == f"hub-{said['id']}"
    assert out["text"].startswith("ship the release tonight") and out["name"] == OWNER

    answered = from_owner(client, hook, bridged["chat"], "on it from my pet", "pet-1")
    assert answered.status_code == 200 and answered.json()["outcome"] == "bridged_in", answered.text
    assert from_owner(client, hook, bridged["chat"], "on it from my pet", "pet-1").json()["outcome"] == "bridged_in"
    (message,) = came(client, headers["owner"], chat["id"], "on it from my pet")
    assert message["via"] == relay.KIND and message["author"]["login"] == OWNER
    before = len(pet.messages)
    deliver_events(client)
    assert all(m["text"] != "on it from my pet" for m in pet.messages[before:])
    assert from_owner(client, hook, "hub-unknown", "lost", "pet-2").json()["outcome"] == "ignored"

    gone = client.delete(f"/v1/me/evo-pet/bridges/{bridged['bridge_id']}", headers=hub.owner_web)
    assert gone.status_code == 204, gone.text
    assert bridge_rows(hub.db) == [(relay.KIND, chat["id"], "bot")]
    assert from_owner(client, hook, bridged["chat"], "after", "pet-3").json()["outcome"] == "ignored"


def test_only_the_person_of_a_direct_chat_bridges_it_to_their_pet(hub):
    client, pet, headers = hub.client, hub.pet, hub.headers
    owner_hook = link(hub, hub.owner_web, TOKEN)
    other_hook = link(hub, hub.other_web, OTHER_TOKEN)
    theirs = client.put(f"/v1/chats/direct/{PROJECT}", headers=headers["other"])
    assert theirs.status_code == 201, theirs.text
    chat_id = theirs.json()["id"]
    refused = bridge_to_pet(hub, hub.owner_web, chat_id)
    assert refused.status_code in (403, 404), refused.text
    assert bridge_rows(hub.db) == [] and pet.messages == []

    made = bridge_to_pet(hub, hub.other_web, chat_id)
    assert made.status_code == 201, made.text
    bridged = made.json()
    assert bridge_rows(hub.db) == [(relay.KIND, chat_id, None)]
    answered = from_owner(client, other_hook, bridged["chat"], "a word from my pet", "pet-1")
    assert answered.json()["outcome"] == "bridged_in", answered.text
    (message,) = came(client, headers["other"], chat_id, "a word from my pet")
    assert message["via"] == relay.KIND and message["author"]["login"] == OTHER
    said = sent(client, headers["other"], chat_id, "what runs tonight")
    deliver_events(client)
    (out,) = [m for m in pet.messages if m["id"] == f"hub-{said['id']}"]
    assert out["chat"] == bridged["chat"] and out["text"].startswith("what runs tonight")
    assert all(m["text"] != "a word from my pet" for m in pet.messages)
    assert from_owner(client, owner_hook, bridged["chat"], "not mine", "pet-2").json()["outcome"] == "ignored"
    assert came(client, headers["other"], chat_id, "not mine") == []


def test_a_member_without_a_linked_pet_bridges_nothing(hub):
    chat = created(hub.client, hub.headers["owner"], title="Release team", agents=[PROJECT])
    refused = bridge_to_pet(hub, hub.owner_web, chat["id"])
    assert refused.status_code == 409 and refused.json()["message"] == bridge.NOT_LINKED
    assert bridge_rows(hub.db) == [] and hub.pet.calls == []
