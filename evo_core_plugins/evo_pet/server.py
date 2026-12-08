"""The evo-pet channel: a member links their own relay from the web, decisions and notices go to it as evo-pet/1 notes,
and the relay's signed webhook brings answers and chat messages back (``docs/evo-pet-plugin.md``)."""

from __future__ import annotations

import json
import logging
import secrets
import time
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from evo_agents.hub.server import core_plugin_api as hub

from . import bridge, notes
from .relay import CLEARED, KIND, Relay, RelayError, channel_error, plugin, relay_url, signed

log = logging.getLogger(__name__)

WEBHOOK_PATH = "/v1/hooks/evo-pet/webhook/{hook}"
MAX_WEBHOOK_BYTES = 64 * 1024
MAX_SKEW_SECONDS = 300
MAX_TOKEN_CHARS = 512
EVENT_HEADER = "x-evo-pet-event"
TIMESTAMP_HEADER = "x-evo-pet-timestamp"
SIGNATURE_HEADER = "x-evo-pet-signature"
# The 422 answer_decision gives words its filter of secrets masks, word for word: the API does not export it.
HUBS_HOLDS_SECRET = (
    "the answer looks like it holds a secret (a token, a key or a password), so the hub kept none of it: "
    "answer again without it, and give a credential on the hub"
)
HOLDS_SECRET = (
    "That answer looks like it holds a secret (a token, a key or a password), so the hub kept none of it: answer "
    "again on the hub without it, and give a credential there."
)
NO_LINK = "That link code is not one the hub knows: it was used, it expired, or its web session ended."
BAD_RELAY = "relay_url is an https URL (http for a loopback host alone) with no user, query or fragment"
RELAY_REFUSED = "The relay refused the token: give the token of an evo-pet source, as the relay made it."
RELAY_UNREACHABLE = "The hub could not reach the relay: {why}"
SETTLED_STATES = {"answered", "cancelled", "expired"}

me_router = APIRouter(prefix="/v1/me", tags=["evo-pet"], responses={401: {"model": hub.ErrorBody}})
relay_router = APIRouter(prefix="/v1/hooks/evo-pet", tags=["evo-pet"])


def webhook_url(config, hook: str) -> str | None:
    return hub.web_url(config, WEBHOOK_PATH.format(hook=hook))


class EvoPetChannel(hub.Channel):
    """Sends notifications to a member's evo-pet relay as notes."""

    needs_session = True

    async def prepare(self, conn, notification: hub.Outgoing) -> hub.Outgoing:
        return await hub.prepare(conn, notification, CLEARED)

    async def send(self, notification: hub.Outgoing, config: dict) -> str | None:
        relay = Relay.of(config)
        if relay is None:
            raise hub.ChannelGone("the channel names no evo-pet relay: link it again")
        edit = (notification.extra or {}).get("edit")
        if notification.kind == "decision" and isinstance(edit, dict):
            return await self._settle(relay, notification, edit)
        hook = config.get("hook")
        reply = webhook_url(self.config, hook) if isinstance(hook, str) else None
        note = notes.note_of(notification, hub.web_url(self.config, notification.link), reply)
        try:
            await relay.call("POST", "/v1/notes", note)
        except RelayError as exc:
            raise channel_error(exc) from None
        decision = (notification.extra or {}).get("decision")
        if notification.kind == "decision" and isinstance(decision, dict) and decision.get("state") != "open":
            await self._close(relay, notification, note["key"], decision.get("state"))
        return note["key"]

    async def _settle(self, relay: Relay, notification: hub.Outgoing, edit: dict) -> str:
        key = notes.key_of(notification)
        extra = notification.extra or {}
        decision = extra.get("decision") if not extra.get("restricted", True) else None
        decision = decision if isinstance(decision, dict) else {}
        state = edit.get("state") or decision.get("state")
        if state not in SETTLED_STATES:
            return key
        if state == "answered" and decision.get("answered_via") == KIND:
            return key
        await self._close(relay, notification, key, state)
        return key

    async def _close(self, relay: Relay, notification: hub.Outgoing, key: str, state: str | None) -> None:
        body = {"reason": notes.CLOSE_REASONS.get(state or "", "closed")}
        if state in SETTLED_STATES:
            body["text"] = notes.settled_words(notification, state)
        try:
            await relay.call("POST", f"/v1/notes/{key}/close", body)
        except RelayError as exc:
            if exc.status == 404:
                return
            raise channel_error(exc) from None


class EvoPetStatus(BaseModel):
    linked: bool = Field(description="an evo-pet relay of the member's is linked")
    enabled: bool = Field(description="the hub sends to it; false once the relay refused the hub's token")
    relay_url: str | None = Field(description="the relay the notes go to")
    source_id: str | None = Field(description="the relay's id of the source the hub writes as")
    linked_at: datetime | None
    disabled_reason: str | None = Field(description="why the hub stopped sending to the relay")


class EvoPetLinkCode(BaseModel):
    code: str = Field(description="give it, with the relay's URL, token and secret, to POST /v1/hooks/evo-pet/link")
    expires_at: datetime = Field(description="10 minutes after it was made; it links one relay, once")


class EvoPetLinkIn(BaseModel):
    code: str = Field(min_length=1, max_length=64, description="the code POST /v1/me/evo-pet/link made")
    relay_url: str = Field(min_length=1, max_length=300, description="the relay's base URL")
    token: str = Field(min_length=1, max_length=MAX_TOKEN_CHARS, description="the source token the relay made")
    secret: str = Field(min_length=1, max_length=MAX_TOKEN_CHARS, description="the source's webhook secret")


class EvoPetLinked(BaseModel):
    login: str
    source_id: str
    inbound: bool = Field(description="the relay sends the owner's chat messages to the hub")


async def _status(conn, user: hub.Session) -> EvoPetStatus:
    found = await hub.linked_channel(conn, plugin(), user, KIND)
    config = {} if found is None else found.config
    return EvoPetStatus(
        linked=found is not None,
        enabled=found is not None and found.enabled,
        relay_url=config.get("relay_url"),
        source_id=config.get("source_id"),
        linked_at=None if found is None else found.linked_at,
        disabled_reason=None if found is None else found.disabled_reason,
    )


@me_router.get("/evo-pet", response_model=EvoPetStatus)
async def show(request: Request, user: hub.Caller) -> EvoPetStatus:
    """Whether an evo-pet relay of the caller's is linked; never its token or secret."""
    async with hub.begin(request) as conn:
        return await _status(conn, user)


@me_router.post(
    "/evo-pet/link", status_code=201, response_model=EvoPetLinkCode, responses={403: {"model": hub.ErrorBody}}
)
async def make_link(request: Request, user: hub.WebSession) -> EvoPetLinkCode:
    """A one-time code that links an evo-pet relay to the caller for 10 minutes, from a web session only, which the
    link then lives no longer than."""
    async with hub.begin(request) as conn:
        made = await hub.link_code(conn, plugin(), user, KIND)
    log.info("evo-pet link code made", extra={"login": user.login})
    return EvoPetLinkCode(code=made.code, expires_at=made.expires_at)


@me_router.delete("/evo-pet", response_model=EvoPetStatus)
async def unlink(request: Request, user: hub.Caller) -> EvoPetStatus:
    """Unlink the caller's evo-pet: the channel and the deliveries waiting for it go."""
    async with hub.begin(request) as conn:
        if await hub.unlink_channel(conn, plugin(), KIND, user.user_id, by="web"):
            log.info("evo-pet unlinked", extra={"login": user.login, "by": "web"})
        return await _status(conn, user)


@relay_router.post(
    "/link",
    status_code=201,
    response_model=EvoPetLinked,
    responses={
        404: {"model": hub.ErrorBody},
        422: {"model": hub.ErrorBody},
        502: {"model": hub.ErrorBody},
    },
)
async def link(request: Request, body: EvoPetLinkIn) -> EvoPetLinked:
    """Link the relay ``relay_url`` with its source ``token`` and webhook ``secret`` to the member whose web session
    made ``code``: the hub checks the token with the relay and points the source's inbound URL at its webhook."""
    url = relay_url(body.relay_url)
    if url is None:
        raise HTTPException(422, BAD_RELAY)
    relay = Relay(url, body.token)
    config = hub.hub_config(request)
    hook = secrets.token_urlsafe(24)
    async with hub.begin(request) as conn:
        session = await hub.redeem_link_code(conn, plugin(), KIND, body.code)
        if session is None:
            raise HTTPException(404, NO_LINK)
        source = await _source(relay)
        inbound = webhook_url(config, hook)
        if inbound is not None:
            await _relay_call(relay, "PATCH", "/v1/source", {"inbound_url": inbound})
        stored = {"relay_url": url, "source_id": source, "hook": hook, "token": body.token, "secret": body.secret}
        member = await hub.link_channel(conn, plugin(), session, KIND, stored, unique_on=("relay_url", "source_id"))
    log.info("evo-pet linked", extra={"login": member.login, "source": source})
    return EvoPetLinked(login=member.login, source_id=source, inbound=inbound is not None)


async def _relay_call(relay: Relay, method: str, path: str, body: dict | None = None) -> dict:
    try:
        return await relay.call(method, path, body)
    except RelayError as exc:
        if exc.status in (401, 403):
            raise HTTPException(422, RELAY_REFUSED) from None
        raise HTTPException(502, RELAY_UNREACHABLE.format(why=exc)) from None


async def _source(relay: Relay) -> str:
    found = await _relay_call(relay, "GET", "/v1/source")
    source = found.get("id")
    if not isinstance(source, str) or not source or len(source) > 100:
        raise HTTPException(502, RELAY_UNREACHABLE.format(why="it named no source"))
    return source


class WebhookAnswer(BaseModel):
    ok: bool = True
    outcome: str = Field(description="what the hub did with the delivery")


async def _signed_body(request: Request, member: hub.Member) -> bytes:
    raw = await request.body()
    if len(raw) > MAX_WEBHOOK_BYTES:
        raise HTTPException(413, "a delivery of the relay is never this large")
    timestamp = request.headers.get(TIMESTAMP_HEADER, "")
    given = request.headers.get(SIGNATURE_HEADER, "")
    secret = member.config.get("secret")
    fresh = timestamp.isdigit() and abs(time.time() - int(timestamp)) <= MAX_SKEW_SECONDS
    if not isinstance(secret, str) or not fresh or not signed(secret, timestamp, raw, given):
        log.warning("evo-pet delivery refused: its signature or timestamp is wrong")
        raise HTTPException(401, f"the header {SIGNATURE_HEADER} does not sign this delivery")
    return raw


@relay_router.post(
    "/webhook/{hook}",
    response_model=WebhookAnswer,
    responses={
        401: {"model": hub.ErrorBody},
        404: {"model": hub.ErrorBody},
        409: {"model": hub.ErrorBody},
        413: {"model": hub.ErrorBody},
        422: {"model": hub.ErrorBody},
    },
)
async def webhook(request: Request, hook: str) -> WebhookAnswer:
    """A linked relay's deliveries, signed with its source's secret: ``answer`` (an answer to a note of a decision)
    and ``message`` (the owner's chat message to a bridged chat)."""
    async with hub.begin(request) as conn:
        member = await hub.find_member(conn, plugin(), KIND, {"hook": hook}) if len(hook) <= 64 else None
    if member is None:
        raise HTTPException(404, "no evo-pet is linked at this webhook")
    raw = await _signed_body(request, member)
    try:
        payload = json.loads(raw)
    except ValueError:
        raise HTTPException(422, "a delivery is a JSON object") from None
    if not isinstance(payload, dict):
        raise HTTPException(422, "a delivery is a JSON object")
    event = request.headers.get(EVENT_HEADER, "")
    if event == "answer":
        return WebhookAnswer(outcome=await _answer(request, member, payload))
    if event == "message":
        return WebhookAnswer(outcome=await bridge.came_in(request, member, payload))
    return WebhookAnswer(outcome="ignored")


async def _answer(request: Request, member: hub.Member, payload: dict) -> str:
    key = payload.get("key")
    decision_id = notes.decision_of(key) if isinstance(key, str) else None
    if decision_id is None:
        raise HTTPException(404, "the hub takes answers to the notes of its decisions alone")
    option, text = payload.get("option"), payload.get("text")
    option = option if isinstance(option, str) and option else None
    text = text if isinstance(text, str) and text.strip() else None
    if option is None and text is None:
        raise HTTPException(422, "an answer has an option or words")
    try:
        async with hub.begin(request) as conn:
            await hub.answer_decision(conn, member, decision_id, CLEARED, option=option, text=text)
    except hub.Refused as exc:
        await _refused(member, key, decision_id, exc)
        raise
    log.info("evo-pet answer taken", extra={"login": member.login, "decision_id": decision_id})
    return "answered"


async def _refused(member: hub.Member, key: str, decision_id: int, exc: hub.Refused) -> None:
    detail = str(exc.detail)
    body = None
    if exc.status_code == 422 and detail == HUBS_HOLDS_SECRET:
        body = {"reason": "closed", "text": HOLDS_SECRET}
    elif exc.status_code == 409:
        for state, reason in notes.CLOSE_REASONS.items():
            if detail.startswith(f"decision {decision_id} is {state},"):
                body = {"reason": reason}
    log.info(
        "evo-pet answer refused",
        extra={"login": member.login, "decision_id": decision_id, "status": exc.status_code},
    )
    relay = Relay.of(member.config)
    if body is None or relay is None:
        return
    try:
        await relay.call("POST", f"/v1/notes/{key}/close", body)
    except RelayError as error:
        log.warning("evo-pet note not closed", extra={"decision_id": decision_id, "status": error.status})
