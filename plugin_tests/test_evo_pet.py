import json
import logging
from datetime import UTC, datetime
from functools import partial
from types import SimpleNamespace

import pytest

from tests.hub import live, pg

if not pg.DSN:
    pytest.skip(pg.SKIP_REASON, allow_module_level=True)

from fastapi.testclient import TestClient
from sqlalchemy import insert, select, update

from evo_agents.hub.server import core_plugin_api as hub
from evo_agents.hub.server.app import create_app
from evo_agents.hub.server.notifications.service import deliveries
from evo_agents.hub.server.security import CSRF_HEADER, SESSION_COOKIE, csrf_token, hash_token
from evo_agents.hub.tables import core as tables
from evo_core_plugins.evo_pet import notes, relay, server
from plugin_tests.fake_evo_pet import RELAY_URL, SECRET, SOURCE_ID, TOKEN, FakeRelay, signed_headers
from tests.hub.live import sql
from tests.hub.test_decisions import ANSWER_TEXT, QUESTION, asked, decision
from tests.hub.test_decisions import answered as answered_decision
from tests.hub.test_notifications import alert
from tests.hub.test_plan_runs import plan_body, push, started
from tests.hub.test_runs import OTHER, OWNER, PROJECT, audit_rows, members

ORIGIN = "https://hub.test"
CHANNELS = tables.notification_channels
DELIVERIES = tables.notification_deliveries
OTHER_TOKEN = "evs_other_source_token_01"
SECRET_WORDS = "Use the key sk-live-abcdefghijklmnopqrstuvwxyz0123456789 for the deploy."


@pytest.fixture
def pet(monkeypatch):
    fake = FakeRelay()
    monkeypatch.setattr(relay, "TRANSPORT", fake.transport())
    return fake


def pet_config(db, tmp_path, github):
    return live.hub_config(db, tmp_path, github, **live.web_changes(github))


@pytest.fixture
def client(hub_db, tmp_path, github, pet):
    with TestClient(create_app(pet_config(hub_db, tmp_path, github)), base_url=ORIGIN) as client:
        yield client


@pytest.fixture
def hub_headers(client, github, hub_db) -> dict:
    headers = members(client, github)
    push(client, headers["owner"], plan_body())
    unrestricted(hub_db)
    headers["owner_web"] = web(client, hub_db, OWNER)
    headers["other_web"] = web(client, hub_db, OTHER)
    return headers


def unrestricted(db, clearance: dict | None = None) -> None:
    sinks = tables.project_sinks
    cleared = clearance or {"level": "internal", "location": "any"}
    sql(db, update(sinks).values(clearance=cleared).where(sinks.c.kind == "hub"))


def channel_sink(db, level: str) -> None:
    sinks, p = tables.project_sinks, tables.projects
    ((project_id,),) = sql(db, select(p.c.id).where(p.c.name == PROJECT))
    row = {
        "project_id": project_id,
        "sink_id": relay.KIND,
        "kind": "channel",
        "clearance": {"level": level, "location": "any"},
    }
    sql(db, insert(sinks).values(**row))


def web(client, db, login: str) -> dict:
    token, _ = live.web_session(db, login)
    secret = client.app.state.config.session_secret
    headers = {"Cookie": f"{SESSION_COOKIE}={token}", CSRF_HEADER: csrf_token(secret, hash_token(token))}
    return {**headers, "Origin": ORIGIN}


def link_code(client, headers) -> str:
    made = client.post("/v1/me/evo-pet/link", headers=headers)
    assert made.status_code == 201, made.text
    return made.json()["code"]


def link_body(code: str, **changes) -> dict:
    return {"code": code, "relay_url": RELAY_URL, "token": TOKEN, "secret": SECRET, **changes}


def linked(client, headers) -> dict:
    done = client.post("/v1/hooks/evo-pet/link", json=link_body(link_code(client, headers)))
    assert done.status_code == 201, done.text
    return done.json()


def hook_of(db) -> str:
    ((config,),) = sql(db, select(CHANNELS.c.config).where(CHANNELS.c.kind == relay.KIND))
    return config["hook"]


def deliver(client) -> dict:
    engine, config = client.app.state.engine, client.app.state.config
    return client.portal.call(partial(deliveries.deliver_notifications, engine, config=config))


def pet_deliveries(db) -> list[tuple]:
    query = (
        select(DELIVERIES.c.state, DELIVERIES.c.attempts, DELIVERIES.c.external_id, DELIVERIES.c.last_error)
        .join_from(DELIVERIES, CHANNELS, CHANNELS.c.id == DELIVERIES.c.channel_id)
        .where(CHANNELS.c.kind == relay.KIND)
        .order_by(DELIVERIES.c.id)
    )
    return sql(db, query)


def send_hook(client, hook: str, event: str, payload: dict, **signing):
    body = json.dumps(payload).encode()
    return client.post(
        f"/v1/hooks/evo-pet/webhook/{hook}", content=body, headers=signed_headers(event, body, **signing)
    )


def answer(client, db, key: str, **given):
    payload = {"key": key, "answered_at": datetime.now(UTC).isoformat(), **given}
    return send_hook(client, hook_of(db), "answer", payload)


def sent_decision(client, headers, db, pet, **extra) -> SimpleNamespace:
    linked(client, headers["owner_web"])
    worker, run = started(client, headers)
    made = asked(client, worker, run["id"], **extra)
    assert deliver(client)["failed"] == 0
    key = notes.DECISION_KEY.format(id=made["id"])
    return SimpleNamespace(worker=worker, run=run, decision=made, key=key, note=pet.notes[key])


def test_a_member_links_their_evo_pet_with_a_code_from_a_web_session(client, hub_headers, hub_db, pet):
    assert client.post("/v1/me/evo-pet/link", headers=hub_headers["owner"]).status_code == 403
    assert client.post("/v1/hooks/evo-pet/link", json=link_body("x" * 32)).status_code == 404
    assert pet.calls == []
    code = link_code(client, hub_headers["owner_web"])
    assert (
        client.post("/v1/hooks/evo-pet/link", json=link_body(code, relay_url="http://pet.example")).status_code == 422
    )
    refused = client.post("/v1/hooks/evo-pet/link", json=link_body(code, token="evs_another_token_000"))
    assert refused.status_code == 422 and refused.json()["message"] == server.RELAY_REFUSED
    done = client.post("/v1/hooks/evo-pet/link", json=link_body(code))
    assert done.status_code == 201, done.text
    assert done.json() == {"login": OWNER, "source_id": SOURCE_ID, "inbound": True}
    assert pet.inbound_url == f"{ORIGIN}/v1/hooks/evo-pet/webhook/{hook_of(hub_db)}"
    assert client.post("/v1/hooks/evo-pet/link", json=link_body(code)).status_code == 404
    shown = client.get("/v1/me/evo-pet", headers=hub_headers["owner"]).json()
    assert (shown["linked"], shown["enabled"], shown["relay_url"], shown["source_id"]) == (
        True,
        True,
        RELAY_URL,
        SOURCE_ID,
    )
    assert TOKEN not in json.dumps(shown) and SECRET not in json.dumps(shown)
    gone = client.delete("/v1/me/evo-pet", headers=hub_headers["owner_web"])
    assert gone.status_code == 200 and gone.json()["linked"] is False


def test_a_relay_url_takes_https_or_a_loopback_http_without_user_query_or_fragment():
    assert relay.relay_url("https://pet.test/") == "https://pet.test"
    assert relay.relay_url("http://127.0.0.1:8787") == "http://127.0.0.1:8787"
    assert relay.relay_url("http://localhost:8787/base/") == "http://localhost:8787/base"
    for bad in (
        "http://pet.test",
        "https://user:pw@pet.test",
        "https://pet.test/?a=1",
        "https://pet.test/#x",
        "ftp://x",
    ):
        assert relay.relay_url(bad) is None


def test_a_decision_goes_out_as_a_decide_note_with_its_options_and_recommendation(client, hub_headers, hub_db, pet):
    sent = sent_decision(client, hub_headers, hub_db, pet)
    note, decision_id = sent.note, sent.decision["id"]
    assert note["kind"] == "decide" and note["title"] == QUESTION and note["urgent"] is True
    assert note["options"] == [
        {"id": "sqlite", "label": "Keep SQLite"},
        {"id": "postgres", "label": "Move to Postgres"},
    ]
    assert note["recommended"] == "postgres" and note["source"] == PROJECT
    assert note["link"] == f"{ORIGIN}/inbox?decision={decision_id}"
    assert note["reply"] == {"url": f"{ORIGIN}/v1/hooks/evo-pet/webhook/{hook_of(hub_db)}"}
    assert pet_deliveries(hub_db) == [("delivered", 1, sent.key, None)]
    assert TOKEN not in str(sql(hub_db, select(DELIVERIES.c.last_error, DELIVERIES.c.external_id)))


def test_an_option_from_the_pet_answers_the_decision_via_evo_pet(client, hub_headers, hub_db, pet):
    sent = sent_decision(client, hub_headers, hub_db, pet)
    done = answer(client, hub_db, sent.key, option="postgres", text="Move to Postgres")
    assert done.status_code == 200 and done.json() == {"ok": True, "outcome": "answered"}
    shown = decision(client, hub_headers["owner"], sent.decision["id"])
    assert (shown["state"], shown["answer_option"], shown["answered_by"]) == ("answered", "postgres", OWNER)
    assert shown["answered_via"] == "evo-pet"
    (row,) = audit_rows(hub_db, "decision")
    assert row[1].endswith("via=evo-pet") and row[2] == OWNER
    assert deliver(client)["failed"] == 0
    assert pet.closed == {}
    again = answer(client, hub_db, sent.key, option="sqlite")
    assert again.status_code == 409
    assert decision(client, hub_headers["owner"], sent.decision["id"])["answer_option"] == "postgres"


def test_words_from_the_pet_answer_the_decision_via_evo_pet(client, hub_headers, hub_db, pet):
    sent = sent_decision(client, hub_headers, hub_db, pet)
    assert answer(client, hub_db, sent.key, text=ANSWER_TEXT).status_code == 200
    shown = decision(client, hub_headers["owner"], sent.decision["id"])
    assert (shown["answer_option"], shown["answer_text"], shown["answered_via"]) == (None, ANSWER_TEXT, "evo-pet")


def test_words_that_hold_a_secret_keep_the_hubs_refusal_and_close_the_note(client, hub_headers, hub_db, pet, caplog):
    sent = sent_decision(client, hub_headers, hub_db, pet)
    caplog.set_level(logging.DEBUG)
    refused = answer(client, hub_db, sent.key, text=SECRET_WORDS)
    assert refused.status_code == 422 and refused.json()["message"] == server.HUBS_HOLDS_SECRET
    assert decision(client, hub_headers["owner"], sent.decision["id"])["state"] == "open"
    assert pet.closed[sent.key] == {"reason": "closed", "text": server.HOLDS_SECRET}
    assert SECRET_WORDS not in caplog.text and "sk-live" not in caplog.text


def test_a_delivery_with_a_wrong_signature_an_old_timestamp_or_an_unknown_hook_is_refused(
    client, hub_headers, hub_db, pet
):
    sent = sent_decision(client, hub_headers, hub_db, pet)
    payload = {"key": sent.key, "option": "sqlite", "answered_at": datetime.now(UTC).isoformat()}
    hook = hook_of(hub_db)
    assert send_hook(client, hook, "answer", payload, secret="another-secret").status_code == 401
    assert send_hook(client, hook, "answer", payload, at=1_000_000).status_code == 401
    assert send_hook(client, "no-such-hook", "answer", payload).status_code == 404
    assert decision(client, hub_headers["owner"], sent.decision["id"])["state"] == "open"


def test_another_members_pet_cannot_answer_the_decision(client, hub_headers, hub_db, pet):
    sent = sent_decision(client, hub_headers, hub_db, pet)
    pet.sources[OTHER_TOKEN] = "src-other"
    code = link_code(client, hub_headers["other_web"])
    assert client.post("/v1/hooks/evo-pet/link", json=link_body(code, token=OTHER_TOKEN)).status_code == 201
    configs = [config for (config,) in sql(hub_db, select(CHANNELS.c.config).where(CHANNELS.c.kind == relay.KIND))]
    (other,) = [config["hook"] for config in configs if config["source_id"] == "src-other"]
    payload = {"key": sent.key, "option": "sqlite", "answered_at": datetime.now(UTC).isoformat()}
    refused = send_hook(client, other, "answer", payload)
    assert refused.status_code in (403, 404)
    assert decision(client, hub_headers["owner"], sent.decision["id"])["state"] == "open"


def test_a_decision_answered_elsewhere_gets_its_note_recorded_and_closed(client, hub_headers, hub_db, pet):
    sent = sent_decision(client, hub_headers, hub_db, pet)
    answered_decision(client, hub_headers["owner"], sent.decision["id"], option="sqlite")
    assert deliver(client)["delivered"] >= 1
    closed = pet.closed[sent.key]
    assert closed["reason"] == "answered_elsewhere"
    assert closed["text"].startswith(f"Answered by {OWNER} on ") and closed["text"].endswith(": Keep SQLite")
    assert [row[0] for row in pet_deliveries(hub_db)] == ["delivered", "delivered"]


@pytest.mark.parametrize("state", ["cancelled", "expired"])
def test_a_cancelled_or_expired_decision_gets_its_note_closed(client, hub_headers, hub_db, pet, state):
    sent = sent_decision(client, hub_headers, hub_db, pet)
    d = tables.decisions
    sql(hub_db, update(d).values(state=state).where(d.c.id == sent.decision["id"]))
    assert deliver(client)["delivered"] == 1
    assert pet.closed[sent.key] == {"reason": state, "text": notes.SETTLED[state].format(id=sent.decision["id"])}
    refused = answer(client, hub_db, sent.key, option="sqlite")
    assert refused.status_code == 409


def test_label_a_decision_the_channels_sink_clears_goes_whole(client, hub_headers, hub_db, pet):
    unrestricted(hub_db, {"level": "customer", "location": "any"})
    channel_sink(hub_db, "internal")
    sent = sent_decision(client, hub_headers, hub_db, pet, label="internal")
    assert sent.note["kind"] == "decide" and sent.note["title"] == QUESTION


@pytest.mark.parametrize("by", ["label", "default_label"])
def test_label_a_decision_kept_off_goes_as_its_link_and_takes_no_answer(client, hub_headers, hub_db, pet, by):
    if by == "label":
        channel_sink(hub_db, "public")
        given = {"label": "internal"}
    else:
        unrestricted(hub_db, {"level": "customer", "location": "any"})
        given = {}
    sent = sent_decision(client, hub_headers, hub_db, pet, **given)
    note = sent.note
    assert note["kind"] == "do" and "options" not in note and "reply" not in note
    assert note["link"] == f"{ORIGIN}/inbox?decision={sent.decision['id']}"
    for word in (QUESTION, "Keep SQLite", "Move to Postgres"):
        assert word not in json.dumps(note)
    refused = answer(client, hub_db, sent.key, option="postgres")
    assert refused.status_code in (403, 404)
    assert decision(client, hub_headers["owner"], sent.decision["id"])["state"] == "open"


def test_a_run_failed_notice_goes_as_an_urgent_do_note(client, hub_headers, hub_db, pet):
    linked(client, hub_headers["owner_web"])
    worker, run = started(client, hub_headers)
    assert alert(client, worker, run["id"]).status_code == 201
    assert deliver(client)["failed"] == 0
    (note,) = [note for key, note in pet.notes.items() if key.startswith("hub-notice-")]
    assert note["kind"] == "do" and note["urgent"] is True and note["source"] == PROJECT


def outgoing(**changes) -> hub.Outgoing:
    values = {
        "id": 7,
        "user_id": 1,
        "login": OWNER,
        "kind": "notice",
        "notice_kind": "channel_digest",
        "project": None,
        "run_id": None,
        "decision_id": None,
        "title": "Your digest",
        "body": "Three runs finished.",
        "details": None,
        "link": "/inbox",
        "created_at": datetime.now(UTC),
        "proposal_id": None,
        "extra": {"restricted": False},
    }
    return hub.Outgoing(**{**values, **changes})


def test_a_digest_is_an_fyi_note_that_is_not_urgent_and_an_action_notice_is_a_do():
    digest = notes.note_of(outgoing(), "https://hub.test/inbox", None)
    assert (digest["kind"], digest["urgent"], digest["key"]) == ("fyi", False, "hub-notice-7")
    pushed = notes.note_of(outgoing(notice_kind="push_default_branch"), None, None)
    assert (pushed["kind"], pushed["urgent"]) == ("fyi", True)
    waiting = notes.note_of(outgoing(notice_kind="author_waiting"), None, None)
    assert waiting["kind"] == "do"
    kept = notes.note_of(outgoing(notice_kind="run_failed", project=PROJECT, extra={"restricted": True}), None, None)
    assert "Three runs" not in json.dumps(kept) and "Your digest" not in json.dumps(kept)


def test_relay_errors_reach_the_hub_as_retry_gone_or_undeliverable(client, hub_headers, hub_db, pet):
    linked(client, hub_headers["owner_web"])
    worker, run = started(client, hub_headers)
    pet.fail_next(429, retry_after=30)
    asked(client, worker, run["id"])
    deliver(client)
    ((state, attempts, _, error),) = pet_deliveries(hub_db)
    assert (state, attempts) == ("pending", 0) and "429" in error
    pet.fail_next(422)
    sql(hub_db, update(DELIVERIES).values(next_at=DELIVERIES.c.created_at))
    deliver(client)
    ((state, _, _, error),) = pet_deliveries(hub_db)
    assert state == "failed" and "422" in error and TOKEN not in error
    pet.sources.clear()
    asked(client, worker, run["id"], question="Which cache should it keep?", step_key="3")
    deliver(client)
    shown = client.get("/v1/me/evo-pet", headers=hub_headers["owner"]).json()
    assert shown["enabled"] is False and "link the evo-pet again" in shown["disabled_reason"]
