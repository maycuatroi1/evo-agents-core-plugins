"""The bridge of a Telegram group to a group chat of the hub (API 1.5 of core plugins, ``docs/telegram-plugin.md``):
the hub's bot is the group's transport. ``bridge_model`` holds what the messages become; this module the updates of
a group the webhook hands it and the event ``chat.bridge`` the hub sends the plugin.

A chat admin makes a code on the hub (POST /v1/chats/{id}/bridges/code, kind ``telegram``) and sends ``/link <code>``
in the group, the bot a member of it (``hub.bridge_link``); a Telegram admin of the group takes it off with
``/unlink``, and so does the hub (a hub admin, the chat's page, the CLI). The bot taken out of the group (the update
my_chat_member, or a 403 on a message) unlinks it (``hub.bridge_unlink`` by bot); a group that becomes a supergroup
takes the bridge with it to its new chat id (``hub.bridge_move``), from the message that says so or from the 400
that names it.

In from the group: a message of someone who linked their Telegram account to the hub (their private chat with the
bot, ``server``) goes to the chat as theirs (``hub.bridge_send``), its photo or document with it (``hub.bridge_attach``,
within the 20 MB a bot may fetch from Telegram and the hub's own limit), a reply to a message the bridge carried in
its thread; ``@<bot>`` mentions the chat's agent and ``@<username>`` of a linked account its member's login. Someone
who linked nothing is told once how to link, and what they write stays out of the hub. A group that is not bridged
gets no answer: with privacy mode off the bot reads every message there.

Another bot of the group (Telegram hands a bot the messages of other bots once Bot-to-Bot Communication Mode is on
in @BotFather) comes in only when a hub admin linked it to a member with no web session (``PUT
/v1/admin/users/{login}/channels/telegram`` with its ``user_id``): then as that member, like a person, so ``@<bot>``
in its message starts the chat's agent and its reply to the agent's message continues that thread. A bot linked to
no member is never answered and stays out, and a bot's ``/link``, ``/unlink``, ``/botturns`` or ``/start`` does
nothing, so two bots cannot talk each other into a loop or take the bridge off. In one thread of the hub bots take at
most ``bridge_model.bot_turn_limit`` turns after a person last wrote there (``MAX_BOT_TURNS``, 4, unless the group
set another bound), each marked ``[turn n/4]``; the next ends the chain: the group is told once, naming the person
who opened it, and the bots' messages there stay out until a person writes in the thread again. ``/botturns <n>``
sets the bound of the group and ``/botturns off`` takes it off (marks ``[turn n]``), from an admin of the group or a
person linked to the hub; ``/botturns`` alone says what it is. Setting it forgets the chains counted so far.
``/stopbots`` ends the chain of every thread the bridge knows at once, from an admin of the group or anyone linked to
the hub, a linked bot too (stopping starts no loop), and a message of the chat with a line ``/stopbots`` alone ends
the chain of its thread before it goes out, the line shown as a notice: the chat's agent stops a back-and-forth with
another bot itself. A bot's reply to the bridge's notice of either stays out.

Out to the group (the event): a new message of the chat as ``hub.bridge_message`` lets it out (None: nothing goes),
once, as HTML within 4096 characters, cut with a link to the hub when long; a run's progress as one message that is
edited; the agent's ✅ and ❌ on a message the bridge carried as the bot's reaction (a person's stays on the hub).
The files attached to a message (``BridgeMessage.files``, their bytes from ``hub.bridge_file`` under the same channel
check) go with it: a photo within 10 MB with sendPhoto, any file within 50 MB with sendDocument, as replies to the
message, or the first of them with its author as the caption when the message is files alone; a larger file stays on
the hub, named in the message with a link to it there. One try of the event uploads at most MAX_MEDIA_BYTES after its
first file, so that it ends within the hub's 30 seconds; the rest go on the next try. At most 20 messages a minute go
to one group (``bridge_model.Pace``): a message that would wait longer than MAX_WAIT_SECONDS fails its try with
``Later``, whose ``retry_after`` tells the hub when the pace lets it go, and the hub sends the event again then. A 429
fails it the same way with Telegram's retry_after, and files left for the next try with 1 second.

While a run that a message of the group started is at work (``bridge_model.TYPING_STATES``), the bot shows as typing
in the group: sendChatAction every TYPING_SECONDS, from a loop of the process that took the run's progress, until no
run of the bridge is at work or TYPING_FOR_SECONDS passed for each.

The bridge keeps in its state (``hub.bridge_set_state``) the group's message of each of the last hub messages it
carried (``ids``), the files of a message still to go (``files``), the progress message of each of the last runs
(``runs``), the runs at work and until when (``typing``), the chat's agent once it spoke (``agent``), the senders
told how to link (``told``), the thread of the hub each of the last group messages it carried is in (``threads``)
and the turns of bots in the last threads (``chains``), and which of the hub's messages came from a bot (``bots``): the
progress of a run a bot started does not go to the group, so the agent's answer is the last message the bot gets.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Coroutine
from typing import Any

from evo_agents.hub.server import core_plugin_api as hub

from . import bridge_model as model
from . import model as telegram
from . import server

log = logging.getLogger(__name__)

MAX_WAIT_SECONDS = 5.0  # how long a message waits for the group's pace within one try of its event
TYPING_SECONDS = 4.0  # Telegram shows a chat action for 5 s at most: the bot says it again within that
TYPING_FOR_SECONDS = 30 * 60.0  # the longest one run shows the bot typing, the hub's time cap of a chat run's turn
GONE_STATES = frozenset({"left", "kicked"})
ADMIN_STATES = frozenset({"creator", "administrator"})
LINKED = (
    "This group is bridged to a chat of the hub. Messages of people who linked their Telegram account to the hub "
    "go there; the chat's messages come here. /unlink (a group admin) takes the bridge off."
)
LINK_FAILED = (
    "That code did not work: it was used, it expired, or it was not one of the hub's. Make a new one on the hub."
)
NOT_BRIDGED = "This group is not bridged to a chat of the hub."
UNLINKED = "This group is no longer bridged to the hub."
ADMINS_ONLY = "Only an admin of this group takes the bridge off."
BOT_TURNS_WHO = "Only an admin of this group, or someone linked to the hub, sets the turns of bots."
BOT_TURNS_USAGE = (
    "Use /botturns <n> (1 to 1000 turns of bots in one thread) or /botturns off; /stopbots stops the bots now."
)
STOP_BOTS_WHO = "Only an admin of this group, or someone linked to the hub, stops the bots."
HOW_TO_LINK = (
    "{name}, what you write here does not reach the hub until you link your Telegram account: on the hub, open "
    "Inbox, Telegram, and open the link it gives in your private chat with @{bot}."
)
TOO_LARGE = "That file is larger than a bot may fetch from Telegram (20 MB): put it on the hub."

clock = time.monotonic  # what the pace reads; tests move it instead of waiting
PACE = model.Pace(lambda: clock())
wall = time.time  # what the typing deadlines in a bridge's state are read against, the same in every process
_typing_loops: dict[int, asyncio.Task] = {}  # the loop of this process that shows the bot typing, by bridge


def _spawn(coroutine: Coroutine) -> asyncio.Task:
    """Run ``coroutine`` beside the event that started it; tests take it instead."""
    return asyncio.get_running_loop().create_task(coroutine)


def plugin() -> hub.Plugin:
    return server.plugin()


def _int(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


async def _keep(conn, bridge: hub.Bridge, state: dict) -> None:
    await hub.bridge_set_state(conn, plugin(), bridge.id, state)


# In from the group


class Group:
    """What the webhook does with one message of a group."""

    def __init__(self, updates: server.Updates, message: dict, chat_id: int):
        self.updates = updates
        self.request = updates.request
        self.message = message
        self.chat_id = chat_id
        self.sender = server._object(message.get("from"))
        text = message.get("text") if isinstance(message.get("text"), str) else message.get("caption")
        self.text = text if isinstance(text, str) else ""

    async def handle(self) -> str:
        moved = await self.migrated()
        if moved is not None:
            return moved
        found = telegram.command(self.text)
        if (
            found is not None
            and self.sender.get("is_bot") is True
            and found[0] in ("start", "link", "unlink", "botturns")
        ):
            return "ignored"  # another bot links nothing, takes no bridge off and sets no bound on its own turns
        if found is not None and found[0] == "start":  # a private chat's link, as before: it does not link a group
            return await self.updates.text(self.message, self.chat_id)
        if found is not None and found[0] == "link":
            return await self.link(found[1])
        if found is not None and found[0] == "unlink":
            return await self.unlink()
        if found is not None and found[0] == "botturns":
            return await self.bot_turns(found[1])
        if found is not None and found[0] == "stopbots":
            return await self.stop_bots()
        if not isinstance(self.message.get("message_id"), int):
            return "ignored"
        async with hub.begin(self.request) as conn:
            bridge = await hub.bridge_find(conn, plugin(), server.KIND, self.chat_id)
        if bridge is None:
            return "ignored"
        return await self.bridged(bridge)

    async def migrated(self) -> str | None:
        """A group that became a supergroup: the bridge follows it to its new id. None for another message."""
        to, came_from = _int(self.message.get("migrate_to_chat_id")), _int(self.message.get("migrate_from_chat_id"))
        if to is None and came_from is None:
            return None
        old, new = (self.chat_id, to) if to is not None else (came_from, self.chat_id)
        async with hub.begin(self.request) as conn:
            if await move(conn, old, new):
                log.info("telegram bridge moved to a supergroup")
        return "moved"

    async def link(self, code: str | None) -> str:
        found = None
        if code is not None and telegram.LINK_CODE.fullmatch(code):
            config = {"by": self.sender["id"]} if _int(self.sender.get("id")) is not None else {}
            try:
                async with hub.begin(self.request) as conn:
                    found = await hub.bridge_link(conn, plugin(), server.KIND, code, self.chat_id, config=config)
            except hub.Refused as exc:
                await self.updates.say(self.chat_id, f"The hub did not bridge this group: {exc.detail}")
                return "refused"
        if found is None:
            await self.updates.say(self.chat_id, LINK_FAILED)
            return "bridge_failed"
        log.info("telegram group bridged", extra={"bridge": found.id, "chat": found.chat_id})
        await self.updates.say(self.chat_id, LINKED)
        return "bridged"

    async def unlink(self) -> str:
        async with hub.begin(self.request) as conn:
            found = await hub.bridge_find(conn, plugin(), server.KIND, self.chat_id)
        if found is None:
            await self.updates.say(self.chat_id, NOT_BRIDGED)
            return "not_bridged"
        if not await self.admin():
            await self.updates.say(self.chat_id, ADMINS_ONLY)
            return "refused"
        async with hub.begin(self.request) as conn:
            await hub.bridge_unlink(conn, plugin(), found.id, by="bot")
        log.info("telegram group unbridged", extra={"bridge": found.id, "by": "group"})
        await self.updates.say(self.chat_id, UNLINKED)
        return "unbridged"

    async def bot_turns(self, arg: str | None) -> str:
        """``/botturns [n|off]``: what bound the turns of bots in one thread have here, or a new one from an admin of
        the group or a person linked to the hub."""
        reply_to = self.message.get("message_id")
        async with hub.begin(self.request) as conn:
            found = await hub.bridge_find(conn, plugin(), server.KIND, self.chat_id)
        if found is None:
            await self.updates.say(self.chat_id, NOT_BRIDGED, reply_to=reply_to)
            return "not_bridged"
        limit = model.bot_turns_arg(arg)
        if limit is None:
            if arg is not None:
                await self.updates.say(self.chat_id, BOT_TURNS_USAGE, reply_to=reply_to)
                return "refused"
            await self.updates.say(
                self.chat_id, model.bot_turns_said(model.bot_turn_limit(found.state)), reply_to=reply_to
            )
            return "bot_turns"
        if not await self.linked() and not await self.admin():
            await self.updates.say(self.chat_id, BOT_TURNS_WHO, reply_to=reply_to)
            return "refused"
        async with hub.begin(self.request) as conn:
            fresh = await hub.bridge_read(conn, plugin(), found.id)
            state = model.with_bot_turns(dict(fresh.state) if fresh is not None else dict(found.state), limit)
            await _keep(conn, found, state)
        log.info("telegram bot turns set", extra={"bridge": found.id, "bot_turns": limit})
        await self.updates.say(self.chat_id, model.bot_turns_said(model.bot_turn_limit(state)), reply_to=reply_to)
        return "bot_turns_set"

    async def stop_bots(self) -> str:
        """``/stopbots``: the chain of bots of every thread the bridge knows ends now, each until a person writes in
        it. An admin of the group or anyone linked to the hub stops them, a linked bot too; a bot refused is not told."""
        reply_to = self.message.get("message_id")
        is_bot = self.sender.get("is_bot") is True
        async with hub.begin(self.request) as conn:
            found = await hub.bridge_find(conn, plugin(), server.KIND, self.chat_id)
        if found is None:
            if not is_bot:
                await self.updates.say(self.chat_id, NOT_BRIDGED, reply_to=reply_to)
            return "not_bridged"
        if not await self.linked(bots=True) and not await self.admin():
            if not is_bot:
                await self.updates.say(self.chat_id, STOP_BOTS_WHO, reply_to=reply_to)
            return "refused"
        async with hub.begin(self.request) as conn:
            fresh = await hub.bridge_read(conn, plugin(), found.id)
            await _keep(conn, found, model.all_ended(dict(fresh.state) if fresh is not None else dict(found.state)))
        log.info("telegram bots stopped", extra={"bridge": found.id, "by_bot": is_bot})
        said = await self.updates.say(self.chat_id, model.BOTS_STOPPED, reply_to=reply_to)
        if said is not None:  # a bot's answer to the notice is not heard
            async with hub.begin(self.request) as conn:
                fresh = await hub.bridge_read(conn, plugin(), found.id)
                if fresh is not None:
                    await _keep(conn, found, model.noticed(dict(fresh.state), said))
        return "bots_stopped"

    async def linked(self, *, bots: bool = False) -> bool:
        """Whether the sender is a person whose Telegram account is linked to a member of the hub, or with ``bots``
        also a bot a hub admin linked to one."""
        sender_id = _int(self.sender.get("id"))
        if sender_id is None or (self.sender.get("is_bot") is True and not bots):
            return False
        async with hub.begin(self.request) as conn:
            return await hub.find_member(conn, plugin(), server.KIND, {"user_id": sender_id}) is not None

    async def admin(self) -> bool:
        """Whether the sender is an admin of the group, as Telegram says now."""
        sender_id = _int(self.sender.get("id"))
        if sender_id is None:
            return False
        try:
            found = await self.updates.bot.call("getChatMember", chat_id=self.chat_id, user_id=sender_id)
        except server.BotApiError as exc:
            log.warning("telegram getChatMember failed", extra={"code": exc.code})
            return False
        return isinstance(found, dict) and found.get("status") in ADMIN_STATES

    async def bridged(self, bridge: hub.Bridge) -> str:
        """A message of the bridged group: in as its sender's member, or a word once to a sender not linked; a bot's
        only when a hub admin linked it, within the turns of bots of its thread."""
        sender_id = _int(self.sender.get("id"))
        if sender_id is None:
            return "ignored"
        is_bot = self.sender.get("is_bot") is True
        async with hub.begin(self.request) as conn:
            member = await hub.find_member(conn, plugin(), server.KIND, {"user_id": sender_id})
            if member is None and is_bot:
                return "ignored"  # a bot nobody linked: never answered, so no two bots loop on the hint
            if member is None:
                fresh = await hub.bridge_read(conn, plugin(), bridge.id)
                state = dict(fresh.state) if fresh is not None else dict(bridge.state)
                if sender_id in (state.get("told") or []):
                    return "not_linked"
                await _keep(conn, bridge, model.told(state, sender_id))
        if member is None:
            bot = await server.bot_username(self.request.app)
            name = str(self.sender.get("first_name") or self.sender.get("username") or "Hello")[:64]
            await self.updates.say(
                self.chat_id, HOW_TO_LINK.format(name=name, bot=bot), reply_to=self.message.get("message_id")
            )
            return "not_linked"
        replied = _int(server._object(self.message.get("reply_to_message")).get("message_id"))
        turn, limit = None, model.MAX_BOT_TURNS
        if is_bot and model.streaming(self.text):
            return "held"  # a streamed answer: its last edit comes in (``edited``)
        if is_bot and await self.status_line(bridge):
            return "status_line"
        if is_bot:
            taken = await self.bot_turn(bridge, replied)
            if taken is None:
                return "chain_ended"
            turn, limit = taken
        files = []
        found = model.file_of(self.message)
        if found is not None:
            attached = await self.attach(member, bridge, found)
            if attached is None and not self.text.strip():
                return "refused"
            files += [attached] if attached is not None else []
        if not self.text.strip() and not files:
            return "ignored"
        bot = await server.bot_username(self.request.app)
        try:
            async with hub.begin(self.request) as conn:
                body = await self.body(conn, member, bridge, bot)
                if turn is not None and turn > 0:
                    body = model.turn_marked(body, turn, limit)
                sent = await hub.bridge_send(
                    conn,
                    member,
                    bridge.id,
                    body,
                    external_id=self.message["message_id"],
                    reply_to=replied,
                    attachment_ids=files,
                )
                fresh = await hub.bridge_read(conn, plugin(), bridge.id)
                state = dict(fresh.state) if fresh is not None else {}
                state = model.remembered(state, "ids", {sent.id: self.message["message_id"]}, model.KEEP_IDS)
                root = sent.thread_root_id if sent.thread_root_id is not None else sent.id
                state = model.threaded(state, self.message["message_id"], root)
                if is_bot:
                    state = model.bot_spoke(state, root, self.message["message_id"])
                    state = model.remembered(state, "bots", {sent.id: self.message["message_id"]}, model.KEEP_IDS)
                    state = model.bot_said(state, self.sender.get("username"), self.message["message_id"])
                else:
                    username = self.sender.get("username")
                    state = model.spoke(state, root, f"@{username}" if isinstance(username, str) else member.login)
                await _keep(conn, bridge, state)
        except hub.Refused as exc:
            if is_bot:  # a bot is not answered: its answer to the refusal would be refused again
                log.info("telegram bot message refused", extra={"bridge": bridge.id, "status": exc.status_code})
                return "refused"
            await self.updates.say(
                self.chat_id, f"The hub did not take that: {exc.detail}", reply_to=self.message.get("message_id")
            )
            return "refused"
        return "bridged_in"

    async def status_line(self, bridge: hub.Bridge) -> bool:
        """Whether a linked bot's message is a status line of its gateway, as the config ``bot_status_patterns`` of the
        projects that enable the plugin says (the hub tells a plugin no project of a chat, so the patterns of every
        such project apply to every bridge): it stays out of the hub, takes no turn of the thread and starts no run;
        the group still shows it. Logged with the pattern's index, never the text."""
        async with hub.begin(self.request) as conn:
            configs = await hub.project_configs(conn, plugin(), None)
        patterns = model.status_patterns([found.values for found in configs])
        matched = model.status_line(self.text, patterns) if patterns else None
        if matched is None:
            return False
        log.info("telegram bot status line kept out", extra={"bridge": bridge.id, "pattern": matched})
        return True

    async def bot_turn(self, bridge: hub.Bridge, replied: int | None) -> tuple[int, int | None] | None:
        """(the turn a linked bot's message takes in the thread it replies to, 0 for one that starts a thread; the
        bound of the bridge, None for none), or None when that thread's bots had their turns: the first time, the group
        is told and the chain ends."""
        async with hub.begin(self.request) as conn:
            fresh = await hub.bridge_read(conn, plugin(), bridge.id)
        state = dict(fresh.state) if fresh is not None else dict(bridge.state)
        limit = model.bot_turn_limit(state)
        if model.a_notice(state, replied):
            return None  # an answer to the bridge's word on the turns of bots: no new thread for it
        root = model.thread_of(state, replied)
        if root is None:
            return 0, limit
        turns, opener, ended = model.chain(state, root)
        if ended:
            return None
        if limit is None or turns < limit:
            return turns + 1, limit
        said = await self.updates.say(
            self.chat_id, model.chain_ended(opener, limit), reply_to=self.message.get("message_id")
        )
        async with hub.begin(self.request) as conn:
            fresh = await hub.bridge_read(conn, plugin(), bridge.id)
            state = model.ended(dict(fresh.state) if fresh is not None else state, root)
            state = model.threaded(state, self.message["message_id"], root)
            if said is not None:  # a bot that answers the notice answers in the ended chain
                state = model.threaded(state, said, root)
            await _keep(conn, bridge, state)
        log.info("telegram chain of bots ended", extra={"bridge": bridge.id, "thread_root": root})
        return None

    async def body(self, conn, member: hub.Member, bridge: hub.Bridge, bot: str) -> str:
        """The text as the hub reads it: its mentions of the bot and of linked accounts made the hub's."""
        names = [name for name in model.usernames(self.text) if name.lower() != bot.lower()]
        logins = {}
        for name in names[:20]:
            found = await hub.find_member(conn, plugin(), server.KIND, {"username": name})
            if found is not None:
                logins[name] = found.login
        agent = bridge.state.get("agent") if isinstance(bridge.state.get("agent"), str) else None
        if agent is None and f"@{bot}".lower() in self.text.lower():
            known = await hub.agents(conn, member)
            agent = known[0].handle if known else None
        return model.inbound_text(self.text, bot, agent, logins)

    async def attach(self, member: hub.Member, bridge: hub.Bridge, found: dict) -> int | None:
        """The file of the message kept on the hub: its id there, or None, the group told why."""
        reply_to = self.message.get("message_id")
        size = _int(found.get("size"))
        if size is not None and size > model.TELEGRAM_DOWNLOAD_BYTES:
            await self.updates.say(self.chat_id, TOO_LARGE, reply_to=reply_to)
            return None
        try:
            data = await self.updates.bot.download(found["id"], model.TELEGRAM_DOWNLOAD_BYTES)
        except server.BotApiError as exc:
            log.warning("telegram file not fetched", extra={"code": exc.code})
            await self.updates.say(
                self.chat_id,
                TOO_LARGE if exc.code == 413 else "That file did not come from Telegram: send it again.",
                reply_to=reply_to,
            )
            return None
        try:
            return await hub.bridge_attach(self.request, member, bridge.id, found["name"], data, found["media_type"])
        except hub.Refused as exc:
            await self.updates.say(self.chat_id, f"The hub did not take that file: {exc.detail}", reply_to=reply_to)
            return None


async def edited(updates: server.Updates, message: dict) -> str:
    """An edit of a group's message (the update edited_message). Only a linked bot's comes in, and only the edit that
    finished a streamed answer (no cursor at its end) of a message the bridge did not carry yet: a bot that streams
    sends a cursor first and edits it into its answer. A person's edit, or a bot's later edit of a message that came in,
    stays on Telegram. Edits still streaming do not count against the group's inbound updates."""
    chat = server._object(message.get("chat"))
    chat_id, message_id = _int(chat.get("id")), _int(message.get("message_id"))
    if chat_id is None or message_id is None or chat.get("type") not in model.GROUP_TYPES:
        return "ignored"
    if server._object(message.get("from")).get("is_bot") is not True:
        return "ignored"
    group = Group(updates, message, chat_id)
    if model.streaming(group.text):
        return "held"
    async with hub.begin(updates.request) as conn:
        bridge = await hub.bridge_find(conn, plugin(), server.KIND, chat_id)
    if bridge is None or model.thread_of(bridge.state, message_id) is not None:
        return "ignored"  # no bridge, or the message came in already
    if not server.inbound(updates.app).allow(chat_id, updates=model.GROUP_INBOUND_UPDATES):
        log.info("telegram update dropped: too many from one chat")
        return "dropped"
    return await group.handle()


async def move(conn, old: int, new: int) -> bool:
    """The bridge of group ``old`` follows it to ``new``; whether there was one."""
    found = await hub.bridge_find(conn, plugin(), server.KIND, old)
    if found is None:
        return False
    try:
        return await hub.bridge_move(conn, plugin(), found.id, new)
    except hub.Refused:  # the new id is bridged already: the old bridge goes
        await hub.bridge_unlink(conn, plugin(), found.id, by="bot")
        return False


async def member_changed(updates: server.Updates, change: dict) -> str:
    """The bot's own membership of a chat changed: out of a bridged group, the bridge goes."""
    chat = server._object(change.get("chat"))
    new = server._object(change.get("new_chat_member"))
    chat_id = _int(chat.get("id"))
    if chat_id is None or chat.get("type") not in model.GROUP_TYPES:
        return "ignored"
    gone = new.get("status") in GONE_STATES or (new.get("status") == "restricted" and new.get("is_member") is False)
    if not gone:
        return "ignored"
    async with hub.begin(updates.request) as conn:
        found = await hub.bridge_find(conn, plugin(), server.KIND, chat_id)
        if found is None:
            return "ignored"
        await hub.bridge_unlink(conn, plugin(), found.id, by="bot")
    log.info("telegram group unbridged", extra={"bridge": found.id, "by": "removed"})
    return "unbridged"


# Out to the group


class Later(Exception):  # noqa: N818 (a try of the event that waits for the group, not an error of the hub)
    """The group's pace or Telegram's 429 holds the message: the event's try fails, and the hub tries it again after
    ``retry_after`` seconds (a hub that serves 1.7 from evo-agents' plan events-out-in-seconds reads it; an older one
    waits its own backoff)."""

    def __init__(self, message: str, retry_after: float):
        super().__init__(message)
        self.retry_after = retry_after


async def _paced(chat_id: int) -> None:
    wait = PACE.wait(chat_id)
    if wait > MAX_WAIT_SECONDS:
        raise Later(f"the group's pace holds the message for {wait:.0f}s", wait)
    if wait > 0:
        await server.pause(wait)


async def _send(
    context: hub.Context,
    bot: server.BotApi,
    bridge: hub.Bridge,
    method: str,
    files: list[server.Upload] | None = None,
    **params,
) -> Any:
    """``method`` to the bridge's group, paced, ``files`` uploaded with it; None when the group is gone (the bridge
    unlinked). A group that became a supergroup gets it there, the bridge moved."""
    chat_id = int(bridge.external_id)
    for _ in range(2):
        if method != "setMessageReaction":
            await _paced(chat_id)
        try:
            if files:
                sent = await bot.upload(method, files, chat_id=chat_id, **params)
            else:
                sent = await bot.call(method, chat_id=chat_id, **params)
        except server.BotApiError as exc:
            if exc.migrate_to is not None:
                async with hub.transaction(context) as conn:
                    await hub.bridge_move(conn, plugin(), bridge.id, exc.migrate_to)
                chat_id = exc.migrate_to
                continue
            if exc.code == 429:
                wait = exc.retry_after or MAX_WAIT_SECONDS
                raise Later(f"Telegram asked to wait {wait:.0f}s", wait) from None
            if server._gone(exc):
                async with hub.transaction(context) as conn:
                    await hub.bridge_unlink(conn, plugin(), bridge.id, by="bot")
                log.info("telegram group unbridged", extra={"bridge": bridge.id, "by": "gone"})
                return None
            raise
        if method != "setMessageReaction":
            PACE.took(chat_id)
        return sent
    return None


def _reply(message_id: int | None) -> dict | None:
    return {"message_id": message_id, "allow_sending_without_reply": True} if message_id else None


class _Gone(Exception):  # noqa: N818 (the group is gone and the bridge unlinked: nothing more goes)
    pass


async def _text(context: hub.Context, bot: server.BotApi, bridge: hub.Bridge, text: str, reply_to: int | None):
    common = {"reply_parameters": _reply(reply_to), "link_preview_options": {"is_disabled": True}}
    try:
        sent = await _send(context, bot, bridge, "sendMessage", text=text, parse_mode=telegram.PARSE_MODE, **common)
    except server.BotApiError as exc:
        if exc.code != 400:
            raise
        log.warning("telegram group refused the HTML: sent as text", extra={"code": exc.code})
        sent = await _send(context, bot, bridge, "sendMessage", text=model.plain(text), **common)
    if sent is None:
        raise _Gone
    return server._sent_id(sent)


async def _upload(
    context: hub.Context,
    bot: server.BotApi,
    bridge: hub.Bridge,
    message_id: int,
    found: hub.BridgeFile,
    caption: str | None,
    reply_to: int | None,
) -> int | None:
    """The file ``found`` of the hub's ``message_id`` to the group; the id of the message it became, or None when the
    hub no longer lets it out or Telegram refused it (a photo refused goes again as a document)."""
    content = await hub.bridge_file(context, plugin(), bridge.id, message_id, found.id)
    method = model.file_method(found.media_type, len(content)) if content else None
    if content is None or method is None:
        return None
    methods = [method, "sendDocument"] if method == "sendPhoto" else [method]
    extra = {"caption": caption, "parse_mode": telegram.PARSE_MODE} if caption else {}
    for each in methods:
        field = "photo" if each == "sendPhoto" else "document"
        upload = server.Upload(field, telegram.upload_name(found.name), content, found.media_type)
        try:
            sent = await _send(context, bot, bridge, each, files=[upload], reply_parameters=_reply(reply_to), **extra)
        except server.BotApiError as exc:
            if exc.code != 400:
                raise
            log.warning("telegram group refused a file", extra={"code": exc.code, "method": each})
            continue
        if sent is None:
            raise _Gone
        return server._sent_id(sent)
    return None


async def _message(context: hub.Context, bot: server.BotApi, bridge: hub.Bridge, payload: dict) -> None:
    message_id = payload["message_id"]
    head = (bridge.state.get("ids") or {}).get(str(message_id))
    pending = (bridge.state.get("files") or {}).get(str(message_id))
    if head is not None and not pending:
        return  # it went already, or came from this group
    async with hub.transaction(context) as conn:
        read = await hub.bridge_message(conn, plugin(), bridge.id, message_id)
    if read is None:
        return
    try:
        await _carry(context, bot, bridge, read, message_id, head, pending)
    except _Gone:
        return


async def _carry(
    context: hub.Context,
    bot: server.BotApi,
    bridge: hub.Bridge,
    read: hub.BridgeMessage,
    message_id: int,
    head: int | None,
    pending: list | None,
) -> None:
    """The message ``read`` and its files to the group, or the files still to go of one that went (``head``)."""
    url = hub.web_url(context.config, read.link)
    going = [found for found in read.files if model.file_method(found.media_type, found.size)]
    left_out = [found.name for found in read.files if not model.file_method(found.media_type, found.size)]
    uploaded = 0
    if head is None:
        reply_to = int(read.reply_to) if read.reply_to and read.reply_to.lstrip("-").isdigit() else None
        if read.author_kind == "agent" and read.thread_root_id is not None:
            # an answer to a bot replies to the bot's message: a bot sees another bot's reply to it in any mode
            reply_to = model.bot_last(bridge.state, read.thread_root_id) or reply_to
        if read.author_kind in ("agent", "person") and not model.a_bots_message(bridge.state, reply_to):
            # a message that names a linked bot, and answers none of its messages, replies to that bot's latest one
            reply_to = model.named_bot(bridge.state, read.body) or reply_to
        root = read.thread_root_id if read.thread_root_id is not None else message_id
        stop = read.author_kind in ("agent", "person") and model.stops_bots(read.body)
        body = model.without_stop(read.body) if stop else read.body
        if stop:  # ended before it goes out: a bot quick to answer it is not heard
            async with hub.transaction(context) as conn:
                fresh = await hub.bridge_read(conn, plugin(), bridge.id)
                if fresh is not None:
                    await _keep(conn, bridge, model.ended(fresh.state, root))
            log.info("telegram bots stopped", extra={"bridge": bridge.id, "thread_root": root, "by": read.author_kind})
        if going and not body.strip():
            first, going = going[0], going[1:]
            caption = model.caption(read.author_kind, read.author, url, left_out)
            head = await _upload(context, bot, bridge, message_id, first, caption, reply_to)
            uploaded = first.size
        if head is None:
            text = model.outbound(read.author_kind, read.author, body, url, left_out)
            head = await _text(context, bot, bridge, text, reply_to)
        if head is None:
            return
        async with hub.transaction(context) as conn:
            await hub.bridge_sent(conn, plugin(), bridge.id, message_id, head)
            fresh = await hub.bridge_read(conn, plugin(), bridge.id)
            if fresh is None:
                return
            state = model.remembered(fresh.state, "ids", {message_id: head}, model.KEEP_IDS)
            state = model.pending_files(state, message_id, [found.id for found in going])
            state = model.threaded(state, head, root)  # a bot's reply to it is in its thread
            if read.author_kind == "person" and read.author:
                state = model.spoke(state, root, read.author)
            if stop:  # a person who stops the bots does not give them their turns again
                state = model.ended(state, root)
            if read.author_kind == "agent" and read.author:
                state["agent"] = read.author
            await _keep(conn, bridge, state)
    else:
        going = [found for found in going if found.id in pending]
    for index, found in enumerate(going):
        if uploaded and uploaded + found.size > telegram.MAX_MEDIA_BYTES:
            raise Later("the files of the message go on the next try, within the hub's time for one", 1.0)
        await _upload(context, bot, bridge, message_id, found, None, head)
        uploaded += found.size
        async with hub.transaction(context) as conn:
            fresh = await hub.bridge_read(conn, plugin(), bridge.id)
            if fresh is None:
                return
            rest = [later.id for later in going[index + 1 :]]
            await _keep(conn, bridge, model.pending_files(fresh.state, message_id, rest))


async def _typing(context: hub.Context, bot: server.BotApi, bridge: hub.Bridge, run_id: int, state: str) -> None:
    """Keep run ``run_id`` in the bridge's state as at work (``model.typing``) while ``state`` is one of
    ``model.TYPING_STATES``, out of it otherwise; with a run at work, start the loop of this process that shows the bot
    typing in the group, unless it runs already."""
    until = wall() + TYPING_FOR_SECONDS if state in model.TYPING_STATES else None
    async with hub.transaction(context) as conn:
        fresh = await hub.bridge_read(conn, plugin(), bridge.id)
        if fresh is None:
            return
        kept = model.typing(fresh.state, run_id, until, wall())
        if kept != dict(fresh.state):
            await _keep(conn, bridge, kept)
    running = _typing_loops.get(bridge.id)
    if model.at_work(kept, wall()) and (running is None or running.done()):
        _typing_loops[bridge.id] = _spawn(_type_while_at_work(context, bot, bridge.id))


async def type_once(context: hub.Context, bot: server.BotApi, bridge_id: int) -> bool:
    """Show the bot typing in the bridge's group (sendChatAction) when its state keeps a run at work; whether it did.
    A refusal of Telegram stops it: the group gone, a 429, a chat that takes no action."""
    async with hub.transaction(context) as conn:
        found = await hub.bridge_read(conn, plugin(), bridge_id)
    if found is None or not model.at_work(found.state, wall()):
        return False
    try:
        await bot.call("sendChatAction", chat_id=int(found.external_id), action="typing")
    except server.BotApiError as exc:
        log.info("telegram typing stopped", extra={"bridge": bridge_id, "code": exc.code})
        return False
    return True


async def _type_while_at_work(context: hub.Context, bot: server.BotApi, bridge_id: int) -> None:
    """``type_once`` every TYPING_SECONDS while it shows the bot typing. Any process of the hub may run one for the
    bridge, since each reads the runs at work from the bridge's state; the loop ends with the last of them."""
    try:
        while await type_once(context, bot, bridge_id):
            await server.pause(TYPING_SECONDS)
    except Exception as exc:  # the typing is a courtesy: what failed it never reaches the event
        log.warning("telegram typing failed", extra={"bridge": bridge_id, "error": type(exc).__name__})
    finally:
        if _typing_loops.get(bridge_id) is asyncio.current_task():
            del _typing_loops[bridge_id]


async def _progress(context: hub.Context, bot: server.BotApi, bridge: hub.Bridge, payload: dict) -> None:
    run_id, state = payload["run_id"], str(payload.get("state") or "")
    await _typing(context, bot, bridge, run_id, state)
    if str(payload.get("message_id")) in (bridge.state.get("bots") or {}):
        return  # a run a bot started: its answer is the last word the bot gets, not a progress line after it
    text = model.progress_text(run_id, state)
    shown = (bridge.state.get("runs") or {}).get(str(run_id))
    if isinstance(shown, int):
        try:
            await _send(context, bot, bridge, "editMessageText", message_id=shown, text=text)
        except server.BotApiError as exc:
            if exc.code != 400:  # "message is not modified", or one deleted in the group: nothing to do
                raise
        return
    started = (bridge.state.get("ids") or {}).get(str(payload.get("message_id")))
    sent = await _send(
        context,
        bot,
        bridge,
        "sendMessage",
        text=text,
        reply_parameters=_reply(started if isinstance(started, int) else None),
        disable_notification=True,
    )
    group_id = server._sent_id(sent)
    if group_id is None:
        return
    async with hub.transaction(context) as conn:
        fresh = await hub.bridge_read(conn, plugin(), bridge.id)
        if fresh is not None:
            await _keep(conn, bridge, model.remembered(fresh.state, "runs", {run_id: group_id}, model.KEEP_RUNS))


async def _reaction(context: hub.Context, bot: server.BotApi, bridge: hub.Bridge, payload: dict) -> None:
    if payload.get("by_kind") != "agent":
        return  # a person's reaction stays on the hub
    emoji = model.reaction(str(payload.get("emoji") or ""))
    target = (bridge.state.get("ids") or {}).get(str(payload.get("message_id")))
    if emoji is None or not isinstance(target, int):
        return
    on = payload.get("added") is True
    reaction = [{"type": "emoji", "emoji": emoji}] if on else []
    try:
        await _send(context, bot, bridge, "setMessageReaction", message_id=target, reaction=reaction)
    except server.BotApiError as exc:
        if exc.code != 400:  # a group that allows no such reaction, or a message deleted there
            raise
        log.info("telegram reaction refused", extra={"code": exc.code})


async def on_chat_bridge(params: dict, context: hub.Context) -> dict:
    """What a bridged chat of the hub carries out to its Telegram group (the event ``chat.bridge``)."""
    payload = params["payload"]
    bot = server.BotApi.from_settings(server.settings())
    if bot is None:
        log.warning("telegram bridge event dropped: the channel is not set up")
        return {}
    async with hub.transaction(context) as conn:
        bridge = await hub.bridge_read(conn, plugin(), payload["bridge_id"])
    if bridge is None:
        return {}
    what = payload.get("what")
    if what == "message":
        await _message(context, bot, bridge, payload)
    elif what == "progress":
        await _progress(context, bot, bridge, payload)
    elif what == "reaction":
        await _reaction(context, bot, bridge, payload)
    return {}
