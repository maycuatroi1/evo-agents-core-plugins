"""The bridge of a chat of the hub, a group chat or a direct one, to a chat of the member's evo-pet: the hub's messages
go out from the member's source, and the owner's messages the relay delivers come in as the member's."""

from __future__ import annotations

import logging
import secrets
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from evo_agents.hub.server import core_plugin_api as hub

from .relay import KIND, Relay, RelayError, plugin

log = logging.getLogger(__name__)

MAX_TEXT_CHARS = 8000
MAX_NAME_CHARS = 80
MESSAGE_ID = "hub-{id}"
NOT_LINKED = "Link an evo-pet first: POST /v1/me/evo-pet/link from a web session."
NOT_YOURS = "Only the person of a direct chat bridges it."
NOT_BRIDGED = "The hub did not bridge the chat: its code was used or expired."
BRIDGED = "This chat is bridged to chat #{chat_id} of the hub."

router = APIRouter(prefix="/v1/me", tags=["evo-pet"], responses={401: {"model": hub.ErrorBody}})


class Later(Exception):  # noqa: N818
    def __init__(self, message: str, retry_after: float):
        super().__init__(message)
        self.retry_after = retry_after


class BridgeIn(BaseModel):
    chat_id: int = Field(description="the chat of the hub to bridge: a group chat, or the caller's direct chat")


class EvoPetBridge(BaseModel):
    bridge_id: int
    chat_id: int
    chat: str = Field(description="the id of the evo-pet chat the hub's chat is bridged to")


def external_id(source_id: str, chat: str) -> str:
    return f"{source_id}:{chat}"


@router.post(
    "/evo-pet/bridges",
    status_code=201,
    response_model=EvoPetBridge,
    responses={
        403: {"model": hub.ErrorBody},
        404: {"model": hub.ErrorBody},
        409: {"model": hub.ErrorBody},
        502: {"model": hub.ErrorBody},
    },
)
async def make_bridge(request: Request, body: BridgeIn, user: hub.WebSession) -> EvoPetBridge:
    """Bridge chat ``chat_id`` of the hub to a new chat of the caller's evo-pet, from a web session: an admin of every
    project of a group chat's agents, or the person of a direct chat, whose projects enable the plugin with chats:read
    and chats:write."""
    config = hub.hub_config(request)
    async with hub.begin(request) as conn:
        found = await hub.linked_channel(conn, plugin(), user, KIND)
        relay = None if found is None else Relay.of(found.config)
        if found is None or not found.enabled or relay is None:
            raise HTTPException(409, NOT_LINKED)
        source, hook = found.config["source_id"], found.config["hook"]
        code = await hub.bridge_code(conn, plugin(), user, KIND, body.chat_id)
        chat = "hub-" + secrets.token_hex(8)
        kept = {"user_id": user.user_id, "source_id": source, "hook": hook, "chat": chat}
        made = await hub.bridge_link(conn, plugin(), KIND, code.code, external_id(source, chat), config=kept)
        if made is None:
            raise HTTPException(409, NOT_BRIDGED)
        person = await hub.direct_chat_member(conn, plugin(), KIND, body.chat_id)
        if person is not None and person.user_id != user.user_id:
            raise HTTPException(403, NOT_YOURS)
        link = hub.web_url(config, f"/chats/{body.chat_id}")
        text = BRIDGED.format(chat_id=body.chat_id) + (f"\n{link}" if link else "")
        first = {"id": f"hub-bridge-{made.id}", "chat": chat, "from": "source", "text": text, "sent_at": _now()}
        try:
            await relay.call("POST", "/v1/messages", first)
        except RelayError as exc:
            raise HTTPException(502, f"the relay did not open the chat: {exc}") from None
    log.info("evo-pet chat bridged", extra={"bridge": made.id, "chat": body.chat_id, "login": user.login})
    return EvoPetBridge(bridge_id=made.id, chat_id=body.chat_id, chat=chat)


@router.delete("/evo-pet/bridges/{bridge_id}", status_code=204, responses={404: {"model": hub.ErrorBody}})
async def drop_bridge(request: Request, bridge_id: int, user: hub.WebSession) -> None:
    """Take off a bridge the caller made to their evo-pet."""
    async with hub.begin(request) as conn:
        found = await hub.bridge_read(conn, plugin(), bridge_id)
        if found is None or found.config.get("user_id") != user.user_id:
            raise HTTPException(404, f"no bridge {bridge_id} of yours to an evo-pet")
        await hub.bridge_unlink(conn, plugin(), bridge_id, by="bot")
    log.info("evo-pet chat unbridged", extra={"bridge": bridge_id, "login": user.login})


def _now() -> str:
    return datetime.now(UTC).isoformat()


async def came_in(request: Request, member: hub.Member, payload: dict) -> str:
    chat, message_id, text = payload.get("chat"), payload.get("id"), payload.get("text")
    if payload.get("from") != "owner" or not all(isinstance(value, str) and value for value in (chat, message_id)):
        return "ignored"
    if not isinstance(text, str) or not text.strip():
        return "ignored"
    source = member.config.get("source_id")
    if not isinstance(source, str):
        return "ignored"
    async with hub.begin(request) as conn:
        found = await hub.bridge_find(conn, plugin(), KIND, external_id(source, chat))
        if found is None or found.config.get("hook") != member.config.get("hook"):
            return "ignored"
        if found.config.get("user_id") != member.user_id:
            return "ignored"
        person = await hub.direct_chat_member(conn, plugin(), KIND, found.chat_id)
        if person is not None and person.user_id != member.user_id:
            return "ignored"
        await hub.bridge_send(conn, member, found.id, text, external_id=message_id)
    log.info("evo-pet message bridged in", extra={"bridge": found.id, "login": member.login})
    return "bridged_in"


def _text(read: hub.BridgeMessage, url: str | None) -> str:
    tail = []
    if read.files:
        tail.append("Files: " + ", ".join(found.name for found in read.files))
    if url:
        tail.append(url)
    end = "\n\n" + "\n".join(tail) if tail else ""
    body = read.body.strip()
    room = MAX_TEXT_CHARS - len(end)
    if len(body) > room:
        body = body[: room - 1] + "…"
    return (body + end).strip() or "(a message on the hub)"


def _name(read: hub.BridgeMessage) -> str:
    return (read.author or "hub")[:MAX_NAME_CHARS]


async def on_chat_bridge(params: dict, context: hub.Context) -> dict:
    """What a bridged chat of the hub carries out to the member's evo-pet (the event ``chat.bridge``)."""
    payload = params["payload"]
    if payload.get("what") != "message":
        return {}
    async with hub.transaction(context) as conn:
        found = await hub.bridge_read(conn, plugin(), payload["bridge_id"])
        if found is None:
            return {}
        read = await hub.bridge_message(conn, plugin(), found.id, payload["message_id"])
        hook = found.config.get("hook")
        member = await hub.find_member(conn, plugin(), KIND, {"hook": hook}) if isinstance(hook, str) else None
    if read is None:
        return {}
    relay = None if member is None else Relay.of(member.config)
    if relay is None or member.user_id != found.config.get("user_id"):
        log.info("evo-pet bridge message dropped: the evo-pet is no longer linked", extra={"bridge": found.id})
        return {}
    sent = MESSAGE_ID.format(id=read.id)
    message = {
        "id": sent,
        "chat": found.config["chat"],
        "from": "source",
        "name": _name(read),
        "text": _text(read, hub.web_url(context.config, read.link)),
        "sent_at": read.created_at.isoformat(),
    }
    try:
        await relay.call("POST", "/v1/messages", message)
    except RelayError as exc:
        if exc.status == 429:
            raise Later(str(exc), exc.retry_after or 5.0) from None
        if 400 <= exc.status < 500 and exc.status not in (408, 425):
            log.warning("evo-pet bridge message refused", extra={"bridge": found.id, "status": exc.status})
            return {}
        raise
    async with hub.transaction(context) as conn:
        await hub.bridge_sent(conn, plugin(), found.id, read.id, sent)
    return {}
