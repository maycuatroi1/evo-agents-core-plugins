"""The bridge of a Telegram group to a group chat of the hub (plan chat-bridges, a5): the core plugin telegram as the
bridge's transport, through the API of core plugins 1.5 alone, against the fake Bot API (``fake_telegram.py``) and a
hub of evo-agents at the lock. No call reaches Telegram; the people, groups and files are fictional.

A chat admin's code links a group with ``/link``; the bot removed from the group, or a group admin's ``/unlink``,
takes the bridge off; a group that becomes a supergroup keeps it. A linked member's message comes in as theirs with
its mentions made the hub's and its photo; someone not linked is told once and stays out. A hub message goes out as
HTML within 4096 characters, its table a ``<pre>``, cut with a link to the hub; a run's progress is one message,
edited; its files go as photos and documents, one too large as a link to the hub; the agent's ✅ becomes the
bot's reaction, a person's stays on the hub; and a group gets at most 20 messages a minute."""

from __future__ import annotations

import asyncio
import itertools
import logging
from functools import partial
from types import SimpleNamespace

import pytest

from tests.hub import live, pg

if not pg.DSN:
    pytest.skip(pg.SKIP_REASON, allow_module_level=True)

from fastapi.testclient import TestClient
from sqlalchemy import func, insert, select, update

from evo_agents.hub.plugin import events as plugin_events
from evo_agents.hub.server.app import create_app
from evo_agents.hub.server.chats.repository import bridge_events as chat_bridge_events
from evo_agents.hub.server.chats.repository import store as chat_store
from evo_agents.hub.tables import core as tables
from evo_core_plugins.telegram import bridge, bridge_model, server
from evo_core_plugins.telegram import model as telegram
from plugin_tests.fake_telegram import BOT, bot_left, group_chat, photo_update, private_chat, text_update
from plugin_tests.test_telegram import (
    OTHER_CHAT,
    OWNER_CHAT,
    bot,  # noqa: F401 (a fixture)
    handled,
    new_link,
    telegram_config,
    unrestricted,
    web,
)
from tests.hub.live import sql
from tests.hub.test_chats import created, page, sent
from tests.hub.test_curator import night  # noqa: F401 (a fixture, on this module's web_client)
from tests.hub.test_runs import OTHER, OWNER, PROJECT

GROUP, NEW_GROUP, STRANGER_ID = -1001234, -1009876, 7999
ORIGIN = "https://hub.test"
CHATS = ["chats:read", "chats:write"]
SINK = {"level": "internal", "location": "any"}
PNG = b"\x89PNG\r\n\x1a\n" + b"fake image bytes" * 8
updates = itertools.count(90_000)


@pytest.fixture
def web_client(hub_db, tmp_path, github, bot, s3):  # noqa: F811
    """The hub the fixture night builds on, with the Telegram channel on and a blob store for the group's files."""
    config = telegram_config(hub_db, tmp_path, github, **s3.config())
    with TestClient(create_app(config), base_url=ORIGIN) as client:
        client.app.state.telegram_inbound = server.InboundLimit(updates=1000)
        yield client


@pytest.fixture
def pace(monkeypatch) -> SimpleNamespace:
    """The groups' pace and the typing deadlines on clocks the test moves, and the typing loops the bridge starts
    recorded (``typing``, the bridges they were for) instead of run."""
    now = SimpleNamespace(value=1000.0, wall=1_800_000_000.0, typing=[])
    monkeypatch.setattr(bridge, "clock", lambda: now.value)
    monkeypatch.setattr(bridge, "PACE", bridge_model.Pace(lambda: now.value))
    monkeypatch.setattr(bridge, "wall", lambda: now.wall)
    monkeypatch.setattr(bridge, "_typing_loops", {})

    def spawn(coroutine):
        now.typing.append(coroutine.cr_frame.f_locals["bridge_id"])
        coroutine.close()
        return SimpleNamespace(done=lambda: False)

    monkeypatch.setattr(bridge, "_spawn", spawn)
    return now


def session(client, db, login: str) -> dict:
    """The headers of a write from a page of the hub, in a new web session of ``login``."""
    return {**web(client, db, login), "Origin": ORIGIN}


def channel_sink(db, clearance=SINK) -> None:
    """The project's sink of kind channel ``telegram``: what of its chats may go out to a Telegram group."""
    sinks, p = tables.project_sinks, tables.projects
    ((project_id,),) = sql(db, select(p.c.id).where(p.c.name == PROJECT))
    row = {"project_id": project_id, "sink_id": "telegram", "kind": "channel", "clearance": clearance}
    sql(db, insert(sinks).values(**row))


def link_private(client, headers, chat_id: int, username: str) -> None:
    chat, sender = private_chat(chat_id, username)
    code = new_link(client, headers)
    assert handled(client, text_update(next(updates), chat, sender, f"/start {code}")) == "linked"


def person(user_id: int, username: str | None = None, name: str = "Someone") -> dict:
    found = {"id": user_id, "is_bot": False, "first_name": name}
    return found | ({"username": username} if username else {})


OWNER_TG = person(OWNER_CHAT, "owner_tg", "Owner")
OTHER_TG = person(OTHER_CHAT, "other_tg", "Other")
STRANGER_TG = person(STRANGER_ID, None, "Stranger")


def in_group(client, text: str, sender: dict = OWNER_TG, *, chat: dict | None = None, reply_to: int | None = None):
    update = text_update(next(updates), chat or group_chat(GROUP), sender, text, reply_to=reply_to)
    return handled(client, update), update["message"]["message_id"]


def deliver_events(client) -> dict:
    engine, config = client.app.state.engine, client.app.state.config
    return client.portal.call(partial(plugin_events.deliver, engine, config=config))


def on_hub(client, work):
    async def run(engine):
        async with engine.begin() as conn:
            return await work(conn)

    return client.portal.call(partial(run, client.app.state.engine))


def to_group(fake, chat_id: int = GROUP, method: str = "sendMessage") -> list[dict]:
    return [payload for payload in fake.sent(method) if payload.get("chat_id") == chat_id]


def bridges(db) -> list[tuple]:
    b = tables.chat_bridges
    return sql(db, select(b.c.external_id, b.c.unlinked_via).order_by(b.c.id))


def bridge_code(client, chat_id: int, headers) -> str:
    made = client.post(f"/v1/chats/{chat_id}/bridges/code", json={"kind": "telegram"}, headers=headers)
    assert made.status_code == 201, made.text
    return made.json()["code"]


def hub_bodies(client, headers, chat_id: int) -> list[str]:
    return [message["body"] for message in page(client, headers, chat_id)["messages"]]


@pytest.fixture
def bridged(night, hub_db, bot, pace):  # noqa: F811
    """night's hub with telegram enabled by the project with chats:read and chats:write, its channel sink cleared for
    internal, the owner's and other's Telegram accounts linked (their private chats), and a group chat of the owner and
    the project's agent bridged to the supergroup GROUP with a code the owner made from a web session."""
    client, headers = night.client, night.headers
    enabled = client.post(
        f"/v1/projects/{PROJECT}/plugins/telegram/enable", json={"permissions": CHATS}, headers=headers["owner"]
    )
    assert enabled.status_code == 200, enabled.text
    unrestricted(hub_db)
    channel_sink(hub_db)
    owner_web = session(client, hub_db, OWNER)
    link_private(client, owner_web, OWNER_CHAT, "owner_tg")
    link_private(client, session(client, hub_db, OTHER), OTHER_CHAT, "other_tg")
    chat = created(client, headers["owner"], title="Release team", agents=[PROJECT])
    code = bridge_code(client, chat["id"], owner_web)
    assert in_group(client, f"/link@{BOT} {code}")[0] == "bridged"
    return SimpleNamespace(**vars(night), db=hub_db, fake=bot.fake, waits=bot.waits, chat=chat, web=owner_web)


# Linking


def test_a_code_from_the_chats_page_links_a_group_once_and_a_bad_code_links_nothing(night, hub_db, bot, pace):  # noqa: F811
    client, headers = night.client, night.headers
    path = f"/v1/projects/{PROJECT}/plugins/telegram/enable"
    assert client.post(path, json={"permissions": CHATS}, headers=headers["owner"]).status_code == 200
    channel_sink(hub_db)
    owner_web = session(client, hub_db, OWNER)
    chat = created(client, headers["owner"], title="Release team", agents=[PROJECT])
    code = bridge_code(client, chat["id"], owner_web)
    assert in_group(client, "/link " + "x" * 32)[0] == "bridge_failed"
    assert in_group(client, "/link")[0] == "bridge_failed"
    assert in_group(client, f"/link {code}")[0] == "bridged"
    assert in_group(client, f"/link {code}", chat=group_chat(NEW_GROUP))[0] == "bridge_failed"  # once
    assert bridges(hub_db) == [(str(GROUP), None)]
    said = [payload["text"] for payload in to_group(bot.fake)]
    assert said == [bridge.LINK_FAILED, bridge.LINK_FAILED, bridge.LINKED]
    # A private chat's /start in a group still links nothing, and a group not bridged gets no answer.
    assert in_group(client, f"/start {'y' * 32}", chat=group_chat(NEW_GROUP))[0] == "link_failed"
    assert in_group(client, "hello there", chat=group_chat(NEW_GROUP))[0] == "ignored"
    assert [payload["text"] for payload in to_group(bot.fake, NEW_GROUP)] == [
        bridge.LINK_FAILED,
        server.LINK_FAILED,
    ]


def test_the_bot_taken_out_of_the_group_or_a_group_admins_unlink_takes_the_bridge_off(bridged):
    client, db, fake = bridged.client, bridged.db, bridged.fake
    assert in_group(client, "/unlink", OTHER_TG)[0] == "refused"  # not an admin of the group
    assert to_group(fake)[-1]["text"] == bridge.ADMINS_ONLY
    fake.admins.add((GROUP, OWNER_CHAT))
    assert in_group(client, "/unlink")[0] == "unbridged"
    assert in_group(client, "after the unlink")[0] == "ignored"
    assert bridges(db) == [(str(GROUP), "bot")]
    # Bridged again, then the bot removed from the group: the bridge goes.
    code = bridge_code(client, bridged.chat["id"], bridged.web)
    assert in_group(client, f"/link {code}")[0] == "bridged"
    assert handled(client, bot_left(next(updates), group_chat(GROUP), "member")) == "ignored"
    assert handled(client, bot_left(next(updates), group_chat(GROUP), "kicked")) == "unbridged"
    assert handled(client, bot_left(next(updates), group_chat(GROUP), "left")) == "ignored"
    assert bridges(db) == [(str(GROUP), "bot"), (str(GROUP), "bot")]


def test_a_group_that_becomes_a_supergroup_keeps_its_bridge_from_the_update_or_the_400(bridged):
    client, db, fake, chat, headers = bridged.client, bridged.db, bridged.fake, bridged.chat, bridged.headers
    old = {"id": GROUP, "type": "group", "title": "Release team"}
    update = text_update(next(updates), old, OWNER_TG, "")
    del update["message"]["text"]
    update["message"]["migrate_to_chat_id"] = NEW_GROUP
    assert handled(client, update) == "moved"
    assert bridges(db) == [(str(NEW_GROUP), None)]
    assert in_group(client, "on the new id", chat=group_chat(NEW_GROUP))[0] == "bridged_in"
    # A message out that Telegram answers with the group's new id goes there, and the bridge follows.
    fake.fail_next(400, "Bad Request: group chat was upgraded to a supergroup chat", migrate_to=GROUP)
    sent(client, headers["owner"], chat["id"], "where are we")
    deliver_events(client)
    assert [payload["chat_id"] for payload in fake.sent()][-1] == GROUP
    assert bridges(db) == [(str(GROUP), None)]


# In from the group


def test_a_linked_members_message_comes_in_with_its_mentions_made_the_hubs(bridged):
    client, db, fake, chat, headers = bridged.client, bridged.db, bridged.fake, bridged.chat, bridged.headers
    outcome, first = in_group(client, f"@{BOT} ship the release with @other_tg and @nobody_tg")
    assert outcome == "bridged_in"
    assert in_group(client, "a second word", reply_to=first)[0] == "bridged_in"
    messages = page(client, headers["owner"], chat["id"])["messages"]
    came = {message["body"]: message for message in messages}
    shipped = came[f"@{PROJECT} ship the release with @{OTHER} and @nobody_tg"]
    assert shipped["via"] == "telegram" and shipped["author"]["login"] == OWNER, shipped
    second = came["a second word"]
    assert second["thread_root_id"] == shipped["id"] or second["reply_to"] == shipped["id"], second
    deliver_events(client)
    went = [payload["text"] for payload in to_group(fake)]
    assert not [text for text in went if "ship the release" in text or "a second word" in text], went
    m = tables.chat_messages
    assert sql(db, select(func.count()).where(m.c.chat_id == chat["id"], m.c.via == "telegram")) == [(2,)]


def test_someone_not_linked_is_told_once_how_to_link_and_stays_out_of_the_hub(bridged):
    client, fake, chat, headers = bridged.client, bridged.fake, bridged.chat, bridged.headers
    assert in_group(client, "can I join?", STRANGER_TG)[0] == "not_linked"
    assert in_group(client, "hello?", STRANGER_TG)[0] == "not_linked"
    told = [payload["text"] for payload in to_group(fake) if payload["text"] != bridge.LINKED]
    assert told == [bridge.HOW_TO_LINK.format(name="Stranger", bot=BOT)]
    assert "can I join?" not in hub_bodies(client, headers["owner"], chat["id"])
    assert "hello?" not in hub_bodies(client, headers["owner"], chat["id"])


def test_a_photo_of_the_group_comes_in_as_a_file_of_the_message(bridged):
    client, db, fake, chat, headers = bridged.client, bridged.db, bridged.fake, bridged.chat, bridged.headers
    fake.files["photo-1"] = PNG
    update = photo_update(next(updates), group_chat(GROUP), OWNER_TG, "photo-1", len(PNG), caption="the new screen")
    assert handled(client, update) == "bridged_in"
    (message,) = [item for item in page(client, headers["owner"], chat["id"])["messages"] if item["body"]]
    assert message["body"] == "the new screen"
    a = tables.attachments
    rows = sql(db, select(a.c.name, a.c.size))
    assert rows == [(f"photo-{update['message']['message_id']}.jpg", len(PNG))], rows
    # A file above what a bot may fetch from Telegram is refused with a word, and a text with it still comes in.
    big = photo_update(next(updates), group_chat(GROUP), OWNER_TG, "photo-2", bridge_model.TELEGRAM_DOWNLOAD_BYTES + 1)
    assert handled(client, big) == "refused"
    assert to_group(fake)[-1]["text"] == bridge.TOO_LARGE


# Out to the group


def test_a_hub_message_goes_out_once_as_html_with_its_table_in_pre_and_a_long_one_cut_with_a_link(bridged):
    client, fake, chat, headers = bridged.client, bridged.fake, bridged.chat, bridged.headers
    _, first = in_group(client, "what is left?")
    m = tables.chat_messages
    ((started,),) = sql(bridged.db, select(m.c.id).where(m.c.body == "what is left?"))
    body = "**Left**\n| step | state |\n|---|---|\n| build | done |\n| deploy | <waiting> |"
    answer = sent(client, headers["owner"], chat["id"], body, reply_to=started)
    deliver_events(client)
    deliver_events(client)
    (out,) = [payload for payload in to_group(fake) if payload["text"] != bridge.LINKED]
    assert out["parse_mode"] == "HTML" and out["reply_parameters"]["message_id"] == first, out
    assert out["text"].startswith(f"<b>{OWNER}</b>\n<b>Left</b>\n<pre>step   | state")
    assert "deploy | &lt;waiting&gt;</pre>" in out["text"]
    shown = page(client, headers["owner"], chat["id"])["messages"]
    (mine,) = [item for item in shown if item["id"] == answer["id"]]
    assert [bridged_to["kind"] for bridged_to in mine["bridged_to"]] == ["telegram"]
    # A reply in the group to what went out threads under it on the hub.
    assert in_group(client, "thanks", reply_to=out["message_id"])[0] == "bridged_in"
    # A long message is cut within 4096 characters and links to itself on the hub.
    long = sent(client, headers["owner"], chat["id"], "word " * 2000)
    deliver_events(client)
    cut = to_group(fake)[-1]["text"]
    assert len(cut) <= 4096, len(cut)
    assert cut.endswith(f'/chats/{chat["id"]}?message={long["id"]}">Read the rest on the hub</a>'), cut[-200:]


def test_the_channel_sink_keeps_a_message_above_its_clearance_in_the_hub(bridged):
    client, db, fake, chat, headers = bridged.client, bridged.db, bridged.fake, bridged.chat, bridged.headers
    sinks = tables.project_sinks
    sql(db, update(sinks).values(clearance={"level": "public", "location": "any"}).where(sinks.c.sink_id == "telegram"))
    sent(client, headers["owner"], chat["id"], "kept in the hub")
    deliver_events(client)
    assert [payload["text"] for payload in to_group(fake)] == [bridge.LINKED]


def attached(client, headers, chat_id: int, body: str, *files: tuple[str, str, bytes]) -> dict:
    """A message of ``body`` with ``files`` (name, media type, bytes) attached, as a member posts it from the hub."""
    ids = []
    for name, media_type, content in files:
        target = f"/v1/chats/{chat_id}/attachments"
        up = client.post(
            target, params={"name": name}, content=content, headers={**headers, "Content-Type": media_type}
        )
        assert up.status_code == 201, up.text
        ids.append(up.json()["id"])
    posted = client.post(f"/v1/chats/{chat_id}/messages", json={"body": body, "attachment_ids": ids}, headers=headers)
    assert posted.status_code == 201, posted.text
    return posted.json()


def uploads(fake, method: str, field: str) -> list[tuple[str, bytes, int | None, str | None]]:
    """What went to the group with ``method``: the file's name and bytes, the message it replies to, its caption."""
    return [
        (
            payload["files"][field]["name"],
            payload["files"][field]["content"],
            (payload.get("reply_parameters") or {}).get("message_id"),
            payload.get("caption"),
        )
        for payload in to_group(fake, method=method)
    ]


def test_the_files_of_a_hub_message_go_out_as_a_photo_and_a_document_and_one_too_large_as_a_link(bridged, monkeypatch):
    client, fake, chat, headers = bridged.client, bridged.fake, bridged.chat, bridged.headers
    monkeypatch.setattr(telegram, "MAX_DOCUMENT_BYTES", 200)  # what a bot uploads, small enough for a test's file
    notes = b"step one, then step two\n" * 4
    large = b"z" * 300
    files = [
        ("screen.png", "image/png", PNG),
        ("notes.txt", "text/plain", notes),
        ("all.zip", "application/zip", large),
    ]
    message = attached(client, headers["owner"], chat["id"], "the release, in files", *files)
    deliver_events(client)
    (text,) = [payload for payload in to_group(fake) if payload["text"] != bridge.LINKED]
    assert text["text"].startswith(
        f"<b>{OWNER}</b>\nthe release, in files\nToo large for Telegram, on the hub: all.zip"
    )
    assert text["text"].endswith(f'/chats/{chat["id"]}?message={message["id"]}">Open it on the hub</a>'), text
    head = text["message_id"]
    assert uploads(fake, "sendPhoto", "photo") == [("screen.png", PNG, head, None)]
    assert uploads(fake, "sendDocument", "document") == [("notes.txt", notes, head, None)]
    # Once: the event delivered again sends nothing more.
    deliver_events(client)
    assert len(fake.media()) == 2
    # A message that is files alone goes as its first file, its author the caption, the rest replies to it.
    alone = attached(
        client, headers["owner"], chat["id"], "", ("shot.png", "image/png", PNG), ("more.txt", "text/plain", notes)
    )
    deliver_events(client)
    assert [payload["text"] for payload in to_group(fake)][-1] == text["text"], "no text for files alone"
    (photo, caption) = [(payload["message_id"], payload) for payload in to_group(fake, method="sendPhoto")][-1]
    assert caption["caption"] == f"<b>{OWNER}</b>" and caption["parse_mode"] == "HTML"
    assert uploads(fake, "sendDocument", "document")[-1] == ("more.txt", notes, photo, None)
    shown = page(client, headers["owner"], chat["id"])["messages"]
    (mine,) = [item for item in shown if item["id"] == alone["id"]]
    assert [bridged_to["kind"] for bridged_to in mine["bridged_to"]] == ["telegram"]


def test_a_photo_telegram_refuses_goes_as_a_document_and_the_files_of_one_try_stay_within_its_bytes(
    bridged, monkeypatch
):
    client, db, fake, chat, headers = bridged.client, bridged.db, bridged.fake, bridged.chat, bridged.headers
    fake.fail_next(400, "Bad Request: PHOTO_INVALID_DIMENSIONS", method="sendPhoto")
    attached(client, headers["owner"], chat["id"], "a wide one", ("wide.png", "image/png", PNG))
    deliver_events(client)
    assert [upload[0] for upload in uploads(fake, "sendPhoto", "photo")] == ["wide.png"]  # refused
    assert [upload[:2] for upload in uploads(fake, "sendDocument", "document")] == [("wide.png", PNG)]
    # A try uploads one file and what fits in MAX_MEDIA_BYTES after it; the hub sends the event again for the rest.
    monkeypatch.setattr(telegram, "MAX_MEDIA_BYTES", len(PNG) + 1)
    two = [("first.png", "image/png", PNG), ("second.png", "image/png", PNG)]
    attached(client, headers["owner"], chat["id"], "two of them", *two)
    deliver_events(client)
    assert [upload[0] for upload in uploads(fake, "sendPhoto", "photo")[1:]] == ["first.png"]
    d = tables.plugin_deliveries
    sql(db, update(d).values(next_at=func.now()).where(d.c.state == "pending"))
    deliver_events(client)
    assert [upload[0] for upload in uploads(fake, "sendPhoto", "photo")[1:]] == ["first.png", "second.png"]
    heads = [payload["message_id"] for payload in to_group(fake) if payload["text"].endswith("two of them")]
    assert len(heads) == 1 and {upload[2] for upload in uploads(fake, "sendPhoto", "photo")[1:]} == set(heads)


def test_a_runs_progress_is_one_message_edited_and_the_agents_check_is_a_reaction(bridged):
    client, db, fake, chat = bridged.client, bridged.db, bridged.fake, bridged.chat
    _, first = in_group(client, f"@{BOT} run the checks")
    m = tables.chat_messages
    ((started,),) = sql(db, select(m.c.id).where(m.c.chat_id == chat["id"], m.c.via == "telegram"))

    def moved(state: str):
        async def emit(conn):
            return await chat_bridge_events.progress(conn, chat["id"], started, 41, state)

        assert on_hub(client, emit) == 1

    moved("leased")
    deliver_events(client)
    moved("running")
    deliver_events(client)
    moved("done")

    async def checked(conn):
        return await chat_bridge_events.reaction(
            conn, chat["id"], started, "✅", added=True, count=1, by_kind="agent", by=PROJECT
        )

    async def eyes(conn):
        return await chat_bridge_events.reaction(
            conn, chat["id"], started, "\U0001f440", added=True, count=1, by_kind="agent", by=PROJECT
        )

    async def a_persons(conn):
        return await chat_bridge_events.reaction(
            conn, chat["id"], started, "❌", added=True, count=1, by_kind="person", by=OWNER
        )

    assert on_hub(client, checked) == 1 and on_hub(client, eyes) == 1 and on_hub(client, a_persons) == 1
    deliver_events(client)
    progress = [payload for payload in to_group(fake) if payload["text"].startswith("Run #41")]
    assert len(progress) == 1 and progress[0]["reply_parameters"]["message_id"] == first, progress
    assert progress[0]["text"] == "Run #41: picked up"
    edits = [payload["text"] for payload in to_group(fake, method="editMessageText")]
    assert edits == ["Run #41: working", "Run #41: done"]
    assert {payload["message_id"] for payload in to_group(fake, method="editMessageText")} == {
        progress[0]["message_id"]
    }
    (reacted,) = to_group(fake, method="setMessageReaction")  # neither the 👀 nor a person's ❌ goes out
    assert reacted["message_id"] == first and reacted["reaction"] == [{"type": "emoji", "emoji": "\U0001f44d"}]


def test_a_run_at_work_shows_the_bot_typing_in_the_group_until_it_ends_or_its_time_runs_out(bridged, pace):
    from evo_agents.hub.plugin.calls import CoreContext

    client, db, fake, chat = bridged.client, bridged.db, bridged.fake, bridged.chat
    in_group(client, f"@{BOT} run the checks")
    m, b, p = tables.chat_messages, tables.chat_bridges, tables.projects
    ((started,),) = sql(db, select(m.c.id).where(m.c.chat_id == chat["id"], m.c.via == "telegram"))
    ((bridge_id,),) = sql(db, select(b.c.id))
    ((project_id,),) = sql(db, select(p.c.id).where(p.c.name == PROJECT))
    context = CoreContext("telegram", client.app.state.engine, None, PROJECT, project_id)
    bot = server.BotApi.from_settings(server.settings())

    def moved(run_id: int, state: str) -> None:
        async def emit(conn):
            return await chat_bridge_events.progress(conn, chat["id"], started, run_id, state)

        assert on_hub(client, emit) == 1
        deliver_events(client)

    def typed() -> bool:
        return client.portal.call(partial(bridge.type_once, context, bot, bridge_id))

    def at_work() -> list[str]:
        ((state,),) = sql(db, select(b.c.state).where(b.c.id == bridge_id))
        return bridge_model.at_work(state, pace.wall)

    moved(41, "queued")
    assert (pace.typing, at_work(), typed()) == ([], [], False)
    moved(41, "leased")
    moved(41, "running")
    assert pace.typing == [bridge_id] and at_work() == ["41"], "one loop, started once"
    assert typed() is True
    (action,) = to_group(fake, method="sendChatAction")
    assert action["action"] == "typing"
    moved(41, "done")
    assert (at_work(), typed()) == ([], False)
    # a run that never says it ended stops showing it once TYPING_FOR_SECONDS passed
    moved(42, "running")
    assert typed() is True
    pace.wall += bridge.TYPING_FOR_SECONDS + 1
    assert typed() is False
    assert len(to_group(fake, method="sendChatAction")) == 2


def test_the_typing_state_keeps_the_runs_at_work_and_drops_those_whose_time_ran_out():
    state = bridge_model.typing({"runs": {"7": 1}}, 41, 100.0, now=10.0)
    assert state == {"runs": {"7": 1}, "typing": {"41": 100.0}}
    state = bridge_model.typing(state, 42, 50.0, now=10.0)
    assert bridge_model.at_work(state, 10.0) == ["41", "42"] and bridge_model.at_work(state, 60.0) == ["41"]
    assert bridge_model.typing(state, 41, None, now=60.0) == {"runs": {"7": 1}}
    assert bridge_model.at_work({"typing": "garbled"}, 0.0) == []


def test_a_group_gets_at_most_twenty_messages_a_minute_and_the_rest_later(bridged, pace):
    client, db, fake, chat, headers = bridged.client, bridged.db, bridged.fake, bridged.chat, bridged.headers
    for index in range(25):
        sent(client, headers["owner"], chat["id"], f"line {index}")
    deliver_events(client)
    out = [payload["text"] for payload in to_group(fake) if payload["text"] != bridge.LINKED]
    assert len(out) == bridge_model.GROUP_MESSAGES, out
    assert all(wait <= bridge.MAX_WAIT_SECONDS for wait in bridged.waits)
    d = tables.plugin_deliveries
    held = sql(db, select(func.count()).where(d.c.state == "pending", d.c.attempts > 0))
    assert held == [(5,)]
    pace.value += bridge_model.GROUP_SECONDS + 1
    sql(db, update(d).values(next_at=func.now()).where(d.c.state == "pending"))
    deliver_events(client)
    out = [payload["text"] for payload in to_group(fake) if payload["text"] != bridge.LINKED]
    assert out == [f"<b>{OWNER}</b>\nline {index}" for index in range(25)]


def test_a_message_held_tells_the_hub_how_long_it_waits(pace, monkeypatch):
    """``Later`` carries ``retry_after``: the pace's wait, Telegram's on a 429, which a hub that reads it waits
    instead of its minute of backoff."""
    for _ in range(bridge_model.GROUP_MESSAGES):
        bridge.PACE.took(GROUP)
    with pytest.raises(bridge.Later) as held:
        asyncio.run(bridge._paced(GROUP))
    assert held.value.retry_after == pytest.approx(bridge.PACE.wait(GROUP))
    assert bridge.MAX_WAIT_SECONDS < held.value.retry_after <= bridge_model.GROUP_SECONDS

    class Refusing:
        async def call(self, method, **params):
            raise server.BotApiError(429, "Too Many Requests: retry after 7", retry_after=7)

    group = SimpleNamespace(id="b1", external_id=str(NEW_GROUP))
    with pytest.raises(bridge.Later) as held:
        asyncio.run(bridge._send(SimpleNamespace(), Refusing(), group, "sendMessage", text="hi"))
    assert held.value.retry_after == 7


# The pace and the model


def test_the_pace_holds_a_group_to_twenty_messages_a_minute_and_a_chat_to_one_a_second():
    now = SimpleNamespace(value=0.0)
    pace = bridge_model.Pace(lambda: now.value)
    for _ in range(bridge_model.GROUP_MESSAGES):
        assert pace.wait(GROUP) <= 1.0
        pace.took(GROUP)
        now.value += 1.0
    assert pace.wait(GROUP) == pytest.approx(bridge_model.GROUP_SECONDS - bridge_model.GROUP_MESSAGES)
    assert pace.wait(NEW_GROUP) == 0.0
    now.value += bridge_model.GROUP_SECONDS
    assert pace.wait(GROUP) == 0.0


def test_inbound_mentions_and_outbound_html_as_the_model_makes_them():
    logins = {"other_tg": OTHER}
    said = bridge_model.inbound_text(f"@{BOT.upper()} ask @other_tg", BOT, PROJECT, logins)
    assert said == f"@{PROJECT} ask @{OTHER}"
    assert bridge_model.inbound_text(f"@{BOT} hi", BOT, None, {}) == "hi"
    html = bridge_model.outbound("agent", PROJECT, "```\na < b\n```\nsee `x` and [docs](https://docs.test/a)", None)
    assert html == (
        f'<b>{PROJECT}</b> (agent)\n<pre>a &lt; b</pre>\nsee <code>x</code> and <a href="https://docs.test/a">docs</a>'
    )
    assert bridge_model.outbound("person", OWNER, "", "https://hub.test/chats/1#m2").endswith(
        '<a href="https://hub.test/chats/1#m2">Open it on the hub</a>'
    )
    assert bridge_model.reaction("✅") == "\U0001f44d" and bridge_model.reaction("❌") == "\U0001f44e"
    assert bridge_model.reaction("\U0001f440") is None
    mib = 1024 * 1024
    assert bridge_model.file_method("image/png", 10 * mib) == "sendPhoto"
    assert bridge_model.file_method("image/png", 10 * mib + 1) == "sendDocument"
    assert bridge_model.file_method("image/gif", 1) == "sendDocument"
    assert bridge_model.file_method("application/pdf", 50 * mib) == "sendDocument"
    assert bridge_model.file_method("application/pdf", 50 * mib + 1) is None
    assert bridge_model.caption("agent", PROJECT, "https://hub.test/c", ["big.mov"]) == (
        f"<b>{PROJECT}</b> (agent)\nToo large for Telegram, on the hub: big.mov"
        '\n<a href="https://hub.test/c">Open it on the hub</a>'
    )
    assert live  # the module of evo-agents' test helpers this module reads its hub from


# Another bot of the group

PEER_BOT_ID = 8100
PEER_BOT = {"id": PEER_BOT_ID, "is_bot": True, "first_name": "Peer", "username": "peer_bot"}
STRAY_BOT = {"id": 8200, "is_bot": True, "first_name": "Stray", "username": "stray_bot"}


def peer_linked(bridged) -> dict:
    """A group chat of the owner, the other member and the project's agent bridged to GROUP in place of the fixture's, and
    the peer bot linked by a hub admin to the other member, in place of the private chat they linked."""
    client, headers = bridged.client, bridged.headers
    path = f"/v1/admin/users/{OTHER}/channels/telegram"
    body = {"config": {"user_id": PEER_BOT_ID, "username": "peer_bot"}, "unique_on": ["user_id"]}
    linked = client.put(path, json=body, headers=headers["admin"])
    assert linked.status_code == 200, linked.text
    fake = bridged.fake
    fake.admins.add((GROUP, OWNER_CHAT))
    assert in_group(client, "/unlink")[0] == "unbridged"
    chat = created(client, headers["owner"], title="Two bots", people=[OTHER], agents=[PROJECT])
    assert in_group(client, f"/link {bridge_code(client, chat['id'], bridged.web)}")[0] == "bridged"
    return chat


def came_in(bridged, chat: dict) -> list[dict]:
    return [m for m in page(bridged.client, bridged.headers["owner"], chat["id"])["messages"] if m["via"] == "telegram"]


def test_a_bot_nobody_linked_stays_out_and_is_never_answered(bridged):
    client, fake, chat, headers = bridged.client, bridged.fake, bridged.chat, bridged.headers
    before = len(to_group(fake))
    assert in_group(client, "hello hub", STRAY_BOT)[0] == "ignored"
    assert in_group(client, f"@{BOT} do something", STRAY_BOT)[0] == "ignored"
    fake.admins.add((GROUP, STRAY_BOT["id"]))
    assert in_group(client, "/unlink", STRAY_BOT)[0] == "ignored"  # an admin bot takes no bridge off
    assert len(to_group(fake)) == before  # not even the hint of how to link
    assert bridges(bridged.db) == [(str(GROUP), None)]
    assert not [body for body in hub_bodies(client, headers["owner"], chat["id"]) if "hub" in body or "do" in body]


def test_a_linked_bot_comes_in_as_its_member_and_its_mention_reaches_the_agent(bridged):
    client = bridged.client
    chat = peer_linked(bridged)
    outcome, _ = in_group(client, f"@{BOT} what does the plan say?", PEER_BOT)
    assert outcome == "bridged_in"
    (message,) = came_in(bridged, chat)
    assert message["author"]["login"] == OTHER, message
    assert message["body"] == f"@{PROJECT} what does the plan say?"  # a new thread: no turn yet


STATUS_PATTERNS = [r"⚙ tool .*", r".*\bwaiting for the model\b.*", r"(unclosed"]


def test_a_linked_bots_status_line_stays_out_takes_no_turn_and_a_persons_comes_in(bridged):
    client, headers = bridged.client, bridged.headers
    chat = peer_linked(bridged)
    values = {"bot_status_patterns": STATUS_PATTERNS}
    written = client.post(
        f"/v1/projects/{PROJECT}/plugins/telegram/config", json={"values": values}, headers=headers["owner"]
    )
    assert written.status_code == 200, written.text
    outcome, root = in_group(client, f"@{BOT} ask the peer bot about the release")
    assert outcome == "bridged_in"
    # The bot's gateway lines stay out of the hub, the one across lines too, and take no turn of the thread.
    assert in_group(client, "⚙ tool shell\nls -la", PEER_BOT, reply_to=root)[0] == "status_line"
    assert in_group(client, "  (still waiting for the model)  ", PEER_BOT, reply_to=root)[0] == "status_line"
    # Its answer that only names the same words is not a status line: the pattern must match the whole text.
    assert in_group(client, "The release is ready; ⚙ tool shell ran", PEER_BOT, reply_to=root)[0] == "bridged_in"
    # A person's message is never held back by the patterns.
    assert in_group(client, "⚙ tool shell", reply_to=root)[0] == "bridged_in"
    bodies = [m["body"] for m in came_in(bridged, chat)]
    assert "[turn 1/4] The release is ready; ⚙ tool shell ran" in bodies  # the first turn of the bot in the thread
    assert not [body for body in bodies if "ls -la" in body or "waiting for the model" in body]
    assert bodies[-1] == "⚙ tool shell"


def test_the_status_patterns_as_the_model_reads_them():
    configs = [
        {"bot_status_patterns": ["a.*", "(bad", "a.*", "x" * 201, 7]},
        {},
        {"bot_status_patterns": "not a list"},
        {"bot_status_patterns": [f"p{n}" for n in range(30)]},
    ]
    patterns = bridge_model.status_patterns(configs)
    assert [p.pattern for p in patterns] == ["a.*"] + [f"p{n}" for n in range(bridge_model.MAX_STATUS_PATTERNS - 1)]
    assert bridge_model.status_line("  abc\ndef ", patterns) == 0  # a dot matches across lines
    assert bridge_model.status_line("p3", patterns) == 4
    assert bridge_model.status_line("p3 and more", patterns) is None  # the whole text, not a part of it
    assert bridge_model.status_line("   ", patterns) is None
    assert bridge_model.status_patterns([]) == ()


def test_the_bots_of_a_thread_take_four_turns_then_the_chain_ends_until_a_person_writes(bridged, caplog):
    caplog.set_level(logging.INFO, logger=bridge.log.name)  # as a hub logs: the bridge's records are made
    client, fake = bridged.client, bridged.fake
    chat = peer_linked(bridged)
    outcome, root = in_group(client, f"@{BOT} ask the peer bot about the release")
    assert outcome == "bridged_in"
    for turn in range(1, 5):
        assert in_group(client, f"answer {turn}", PEER_BOT, reply_to=root)[0] == "bridged_in"
    said_before = len(to_group(fake))
    outcome, fifth = in_group(client, "answer 5", PEER_BOT, reply_to=root)
    assert outcome == "chain_ended"
    notice = to_group(fake)[said_before:]
    assert [payload["text"] for payload in notice] == [bridge_model.chain_ended("@owner_tg")]
    assert notice[0]["reply_parameters"]["message_id"] == fifth
    # The bot answering the notice, or the thread again, is not heard and not told again.
    assert in_group(client, "answer 6", PEER_BOT, reply_to=notice[0]["message_id"])[0] == "chain_ended"
    assert in_group(client, "answer 7", PEER_BOT, reply_to=root)[0] == "chain_ended"
    assert len(to_group(fake)) == said_before + 1
    bodies = [m["body"] for m in came_in(bridged, chat) if m["author"]["login"] == OTHER]
    assert bodies == [f"[turn {n}/4] answer {n}" for n in range(1, 5)]
    (ended,) = [record for record in caplog.records if record.getMessage() == "telegram chain of bots ended"]
    assert ended.thread_root is not None
    roots = {m["thread_root_id"] for m in came_in(bridged, chat) if m["author"]["login"] == OTHER}
    assert len(roots) == 1 and None not in roots
    # A person writes in the thread: the bots have four turns again.
    assert in_group(client, "go on", reply_to=root)[0] == "bridged_in"
    assert in_group(client, "answer again", PEER_BOT, reply_to=root)[0] == "bridged_in"
    assert came_in(bridged, chat)[-1]["body"] == "[turn 1/4] answer again"


def test_botturns_off_lets_the_bots_of_a_thread_go_on_and_a_number_sets_the_bound_again(bridged):
    client, fake = bridged.client, bridged.fake
    chat = peer_linked(bridged)
    outcome, root = in_group(client, f"@{BOT} ask the peer bot about the release")
    assert outcome == "bridged_in"
    for turn in range(1, 6):
        in_group(client, f"answer {turn}", PEER_BOT, reply_to=root)
    assert in_group(client, "answer 6", PEER_BOT, reply_to=root)[0] == "chain_ended"
    # Neither a bot nor a stranger sets the bound; a linked person does, and the ended chain goes on.
    said_before = len(to_group(fake))
    assert in_group(client, "/botturns off", PEER_BOT)[0] == "ignored"
    assert in_group(client, "/botturns off", STRANGER_TG)[0] == "refused"
    assert to_group(fake)[-1]["text"] == bridge.BOT_TURNS_WHO
    assert in_group(client, "/botturns lots")[0] == "refused"
    assert to_group(fake)[-1]["text"] == bridge.BOT_TURNS_USAGE
    assert in_group(client, "/botturns")[0] == "bot_turns"
    assert to_group(fake)[-1]["text"] == bridge_model.bot_turns_said(4)
    assert in_group(client, f"/botturns@{BOT} off")[0] == "bot_turns_set"
    assert to_group(fake)[-1]["text"] == bridge_model.bot_turns_said(None)
    assert len(to_group(fake)) == said_before + 4
    for turn in range(1, 9):
        assert in_group(client, f"more {turn}", PEER_BOT, reply_to=root)[0] == "bridged_in"
    bodies = [m["body"] for m in came_in(bridged, chat) if m["author"]["login"] == OTHER]
    assert bodies[-8:] == [f"[turn {n}] more {n}" for n in range(1, 9)]
    # A number puts a bound back, counted from then on.
    assert in_group(client, "/botturns 2")[0] == "bot_turns_set"
    assert to_group(fake)[-1]["text"] == bridge_model.bot_turns_said(2)
    assert in_group(client, "again 1", PEER_BOT, reply_to=root)[0] == "bridged_in"
    assert in_group(client, "again 2", PEER_BOT, reply_to=root)[0] == "bridged_in"
    assert in_group(client, "again 3", PEER_BOT, reply_to=root)[0] == "chain_ended"
    assert to_group(fake)[-1]["text"] == bridge_model.chain_ended("@owner_tg", 2)
    assert came_in(bridged, chat)[-1]["body"] == "[turn 2/2] again 2"


def test_stopbots_ends_the_chains_of_bots_at_once_and_a_bots_answer_to_its_notice_stays_out(bridged):
    client, fake = bridged.client, bridged.fake
    chat = peer_linked(bridged)
    assert in_group(client, "/botturns off")[0] == "bot_turns_set"
    outcome, root = in_group(client, f"@{BOT} ask the peer bot about the release")
    assert outcome == "bridged_in"
    for turn in range(1, 7):
        assert in_group(client, f"answer {turn}", PEER_BOT, reply_to=root)[0] == "bridged_in"
    # A stranger does not stop them and is told so; "/botturns 0" is refused, naming /stopbots.
    assert in_group(client, "/stopbots", STRANGER_TG)[0] == "refused"
    assert to_group(fake)[-1]["text"] == bridge.STOP_BOTS_WHO
    assert in_group(client, "/botturns 0")[0] == "refused"
    assert "/stopbots" in to_group(fake)[-1]["text"]
    # The linked bot itself may stop them: stopping starts no loop.
    said_before = len(to_group(fake))
    assert in_group(client, f"/stopbots@{BOT}", PEER_BOT)[0] == "bots_stopped"
    (notice,) = to_group(fake)[said_before:]
    assert notice["text"] == bridge_model.BOTS_STOPPED
    assert in_group(client, "answer 7", PEER_BOT, reply_to=root)[0] == "chain_ended"
    assert in_group(client, "thanks", PEER_BOT, reply_to=notice["message_id"])[0] == "chain_ended"
    assert len(to_group(fake)) == said_before + 1  # not told again
    bodies = [m["body"] for m in came_in(bridged, chat) if m["author"]["login"] == OTHER]
    assert bodies[-1] == "[turn 6] answer 6"
    # A person writes in the thread: the bots take turns there again, under the group's bound.
    assert in_group(client, "go on", reply_to=root)[0] == "bridged_in"
    assert in_group(client, "answer again", PEER_BOT, reply_to=root)[0] == "bridged_in"
    assert came_in(bridged, chat)[-1]["body"] == "[turn 1] answer again"


def test_a_hub_message_with_a_stopbots_line_ends_the_chain_of_its_thread(bridged, caplog):
    caplog.set_level(logging.INFO, logger=bridge.log.name)  # as a hub logs: the bridge's records are made
    client, fake, headers = bridged.client, bridged.fake, bridged.headers
    chat = peer_linked(bridged)
    asked = sent(client, headers["owner"], chat["id"], "@peer_bot when is the release?")
    deliver_events(client)
    (out,) = [payload for payload in to_group(fake) if "when is the release" in payload.get("text", "")]
    assert in_group(client, "on Friday", PEER_BOT, reply_to=out["message_id"])[0] == "bridged_in"
    closing = "Thanks, that settles it.\n\n`/stopbots`"
    sent(client, headers["owner"], chat["id"], closing, reply_to=asked["id"])
    deliver_events(client)
    (last,) = [payload for payload in to_group(fake) if "settles it" in payload.get("text", "")]
    assert "/stopbots" not in last["text"] and bridge_model.THREAD_STOPPED in last["text"]
    assert in_group(client, "You are welcome!", PEER_BOT, reply_to=last["message_id"])[0] == "chain_ended"
    assert in_group(client, "Bye", PEER_BOT, reply_to=out["message_id"])[0] == "chain_ended"
    assert came_in(bridged, chat)[-1]["body"] == "[turn 1/4] on Friday"
    (stopped,) = [record for record in caplog.records if record.getMessage() == "telegram bots stopped"]
    assert stopped.by == "person" and stopped.thread_root == asked["id"]


def test_the_stop_of_the_bots_as_the_model_keeps_it():
    for body in ("/stopbots", "done\n/stopbots", "done\n\n`/stopbots`", "**/stopbots@hub_bot**\nlater", "/STOPBOTS  "):
        assert bridge_model.stops_bots(body), body
    for body in ("say /stopbots to stop them", "/stopbots now", "`/stopbots` stops them", ""):
        assert not bridge_model.stops_bots(body), body
    assert bridge_model.without_stop("done\n\n/stopbots\n") == f"done\n\n{bridge_model.THREAD_STOPPED}"
    assert bridge_model.without_stop("/stopbots") == bridge_model.THREAD_STOPPED
    state = bridge_model.threaded(bridge_model.spoke({}, 10, "@owner_tg"), 501, 20)
    state = bridge_model.all_ended(state)
    assert bridge_model.chain(state, 10) == (0, "@owner_tg", True)
    assert bridge_model.chain(state, 20) == (0, None, True)
    state = bridge_model.noticed(state, 777)
    assert bridge_model.a_notice(state, 777) and not bridge_model.a_notice(state, 778)
    assert not bridge_model.a_notice(state, None)


def test_a_bots_reply_to_a_hub_message_that_went_out_is_a_turn_of_its_thread(bridged):
    client, fake, headers = bridged.client, bridged.fake, bridged.headers
    chat = peer_linked(bridged)
    asked = sent(client, headers["owner"], chat["id"], "@peer_bot when is the release?")
    deliver_events(client)
    (out,) = [payload for payload in to_group(fake) if "when is the release" in payload.get("text", "")]
    assert in_group(client, "on Friday", PEER_BOT, reply_to=out["message_id"])[0] == "bridged_in"
    answer = came_in(bridged, chat)[-1]
    assert answer["body"] == "[turn 1/4] on Friday"
    assert answer["thread_root_id"] == asked["id"], answer


def test_a_hub_message_that_names_a_linked_bot_replies_to_the_bots_latest_message(bridged):
    client, fake, headers = bridged.client, bridged.fake, bridged.headers
    chat = peer_linked(bridged)
    assert in_group(client, "the nightly report is out", PEER_BOT)[0] == "bridged_in"
    outcome, latest = in_group(client, "and the weekly one", PEER_BOT)
    assert outcome == "bridged_in"
    # A person of the hub names the bot in a new thread: it goes out as a reply to the bot's latest message.
    asked = sent(client, headers["owner"], chat["id"], "@peer_bot when is the release?")
    deliver_events(client)
    (out,) = [payload for payload in to_group(fake) if "when is the release" in payload.get("text", "")]
    assert out["reply_parameters"]["message_id"] == latest, out
    # The bot's answer to it is a turn of that message's thread on the hub.
    outcome, friday = in_group(client, "on Friday", PEER_BOT, reply_to=out["message_id"])
    assert outcome == "bridged_in"
    answer = came_in(bridged, chat)[-1]
    assert answer["thread_root_id"] == asked["id"], answer
    # The agent that names the bot in a thread the bot never spoke in replies to the bot's latest message too.
    other = sent(client, headers["owner"], chat["id"], "who can tell us the date?")
    deliver_events(client)
    agent_answers(bridged, chat, other["id"], "@peer_bot do you know the date?")
    (relayed,) = [payload for payload in to_group(fake) if "do you know the date" in payload.get("text", "")]
    assert relayed["reply_parameters"]["message_id"] == friday, relayed
    # A message that names no linked bot keeps its target: none for one that starts a thread.
    sent(client, headers["owner"], chat["id"], "@someone_else hello")
    deliver_events(client)
    (plain,) = [payload for payload in to_group(fake) if "hello" in payload.get("text", "")]
    assert "reply_parameters" not in plain or plain["reply_parameters"] is None, plain
    state = bridge_model.bot_said({}, "Peer_Bot", 501)
    assert bridge_model.named_bot(state, "@peer_bot when?") == 501
    assert bridge_model.named_bot(state, " @peer_bot--tg when?") == 501  # a hub login of the bot names it too
    assert bridge_model.named_bot(state, "I am asking @peer_bot") is None  # talked about, not to
    assert bridge_model.named_bot(state, "@other_bot when?") is None
    assert bridge_model.named_bot(bridge_model.bot_said({}, None, 501), "@peer_bot when?") is None
    assert bridge_model.a_bots_message({"bots": {"9": 501}}, 501)
    assert not bridge_model.a_bots_message({"bots": {"9": 501}}, 502)
    assert not bridge_model.a_bots_message({}, None)


def test_the_turns_of_a_thread_as_the_model_keeps_them():
    state = bridge_model.threaded({}, 501, 10)
    assert bridge_model.thread_of(state, 501) == 10 and bridge_model.thread_of(state, 502) is None
    assert bridge_model.thread_of(state, None) is None
    assert bridge_model.chain(state, 10) == (0, None, False)
    state = bridge_model.spoke(state, 10, "@owner_tg")
    for _ in range(bridge_model.MAX_BOT_TURNS):
        state = bridge_model.bot_spoke(state, 10)
    assert bridge_model.chain(state, 10) == (4, "@owner_tg", False)
    state = bridge_model.ended(state, 10)
    assert bridge_model.chain(state, 10) == (4, "@owner_tg", True)
    assert bridge_model.chain(bridge_model.spoke(state, 10, OWNER), 10) == (0, OWNER, False)
    assert bridge_model.turn_marked("hi", 2) == "[turn 2/4] hi"
    assert bridge_model.chain_ended(None).startswith("This thread had its 4 turns between bots")
    assert bridge_model.turn_marked("hi", 7, None) == "[turn 7] hi"
    assert bridge_model.chain_ended(None, 9).startswith("This thread had its 9 turns between bots")


def test_the_bound_of_the_turns_of_bots_as_the_model_keeps_it():
    assert bridge_model.bot_turn_limit({}) == bridge_model.MAX_BOT_TURNS
    for broken in (-1, True, "off", 10_000, None):
        assert bridge_model.bot_turn_limit({"bot_turns": broken}) == bridge_model.MAX_BOT_TURNS
    assert [bridge_model.bot_turns_arg(arg) for arg in ("off", "OFF", "unlimited", "12", "1000")] == [0, 0, 0, 12, 1000]
    # "0" reads as no turns at all, not as no bound: the command refuses it and names /stopbots
    assert [bridge_model.bot_turns_arg(arg) for arg in (None, "0", "1001", "-3", "lots", "2.5")] == [None] * 6
    state = bridge_model.ended(bridge_model.spoke({"ids": {"1": 2}}, 10, "@owner_tg"), 10)
    unbounded = bridge_model.with_bot_turns(state, bridge_model.NO_BOUND)
    assert bridge_model.bot_turn_limit(unbounded) is None
    assert bridge_model.chain(unbounded, 10) == (0, "@owner_tg", False) and unbounded["ids"] == {"1": 2}
    assert bridge_model.bot_turn_limit(bridge_model.with_bot_turns(unbounded, 6)) == 6
    for n in range(bridge_model.KEEP_CHAINS + 5):
        state = bridge_model.bot_spoke(state, 1000 + n)
    assert len(state["chains"]) == bridge_model.KEEP_CHAINS
    assert bridge_model.chain({"chains": {"10": "broken"}}, 10) == (0, None, False)


def bot_edit(message_id: int, text: str, sender: dict = PEER_BOT, reply_to: int | None = None) -> dict:
    """The update edited_message of the group's message ``message_id``, now ``text``."""
    update = text_update(next(updates), group_chat(GROUP), sender, text, reply_to=reply_to)
    edited = {**update["message"], "message_id": message_id, "edit_date": 1_760_000_100}
    return {"update_id": update["update_id"], "edited_message": edited}


def test_a_streamed_bot_answer_comes_in_once_from_the_edit_that_finished_it(bridged):
    client = bridged.client
    chat = peer_linked(bridged)
    outcome, root = in_group(client, "a question for the peer bot")
    assert outcome == "bridged_in"
    outcome, streamed = in_group(client, "▉", PEER_BOT, reply_to=root)
    assert outcome == "held"
    assert handled(client, bot_edit(streamed, "The release is on ▉", reply_to=root)) == "held"
    assert handled(client, bot_edit(streamed, "The release is on Friday.", reply_to=root)) == "bridged_in"
    assert handled(client, bot_edit(streamed, "The release is on Friday!", reply_to=root)) == "ignored"
    # A person's edit, and a bot's edit of a message that came in whole, stay on Telegram.
    assert handled(client, bot_edit(root, "a question, edited", OWNER_TG)) == "ignored"
    outcome, whole = in_group(client, "no stream here", PEER_BOT, reply_to=root)
    assert outcome == "bridged_in"
    assert handled(client, bot_edit(whole, "no stream here, edited", reply_to=root)) == "ignored"
    bodies = [m["body"] for m in came_in(bridged, chat) if m["author"]["login"] == OTHER]
    assert bodies == ["[turn 1/4] The release is on Friday.", "[turn 2/4] no stream here"]
    assert bridge_model.streaming("thinking ▉ ") and not bridge_model.streaming("done.")
    assert "edited_message" in server.ALLOWED_UPDATES


def agent_answers(bridged, chat: dict, root_id: int, body: str) -> int:
    """A message of the chat's agent in thread ``root_id``, handed to the bridge as the hub hands a new message."""
    db, m, members = bridged.db, tables.chat_messages, tables.chat_members
    ((profile_id,),) = sql(
        db, select(members.c.profile_id).where(members.c.chat_id == chat["id"], members.c.profile_id.is_not(None))
    )
    ((label,),) = sql(db, select(m.c.label).where(m.c.id == root_id))

    async def answer(conn):
        seq = await chat_store.next_seq(conn, chat["id"])
        row = {"chat_id": chat["id"], "seq": seq, "thread_root_id": root_id, "author_profile_id": profile_id}
        message_id = (
            await conn.execute(insert(m).values(**row, body=body, label=label).returning(m.c.id))
        ).scalar_one()
        said = {"chat_id": chat["id"], "message_id": message_id, "seq": seq, "thread_root_id": root_id, "by": "agent"}
        assert await chat_bridge_events.message(conn, chat["id"], said) == 1
        return message_id

    message_id = on_hub(bridged.client, answer)
    deliver_events(bridged.client)
    return message_id


def test_the_agents_answer_to_a_bot_replies_to_the_bots_message_until_a_person_writes(bridged):
    client, fake = bridged.client, bridged.fake
    chat = peer_linked(bridged)
    outcome, asked = in_group(client, f"@{BOT} what is due on Friday?", PEER_BOT)
    assert outcome == "bridged_in"
    (question,) = came_in(bridged, chat)
    agent_answers(bridged, chat, question["id"], "the release")
    (answer,) = [p for p in to_group(fake) if "the release" in p.get("text", "")]
    assert answer["reply_parameters"]["message_id"] == asked
    outcome, again = in_group(client, "and after it?", PEER_BOT, reply_to=answer["message_id"])
    assert outcome == "bridged_in"
    agent_answers(bridged, chat, question["id"], "the retro")
    (second,) = [p for p in to_group(fake) if "the retro" in p.get("text", "")]
    assert second["reply_parameters"]["message_id"] == again  # the bot's latest message
    # A person writes in the thread: the agent answers the thread again.
    assert in_group(client, "thanks both", reply_to=answer["message_id"])[0] == "bridged_in"
    agent_answers(bridged, chat, question["id"], "you are welcome")
    (third,) = [p for p in to_group(fake) if "you are welcome" in p.get("text", "")]
    assert third["reply_parameters"]["message_id"] == asked  # the thread's first group message
    state = bridge_model.bot_spoke({}, 7, 501)
    assert bridge_model.bot_last(state, 7) == 501 and bridge_model.bot_last(state, 8) is None
    assert bridge_model.bot_last(bridge_model.spoke(state, 7, OWNER), 7) is None


def test_a_run_a_bot_started_shows_no_progress_line_in_the_group(bridged):
    client, fake = bridged.client, bridged.fake
    chat = peer_linked(bridged)
    assert in_group(client, f"@{BOT} what is due?", PEER_BOT)[0] == "bridged_in"
    (started,) = came_in(bridged, chat)

    def moved(state: str):
        async def emit(conn):
            return await chat_bridge_events.progress(conn, chat["id"], started["id"], 77, state)

        assert on_hub(client, emit) == 1
        deliver_events(client)

    moved("leased")
    moved("done")
    assert not [p for p in to_group(fake) if p.get("text", "").startswith("Run #77")]
    assert not to_group(fake, method="editMessageText")
