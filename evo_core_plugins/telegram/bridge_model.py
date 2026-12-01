"""The bridge of a Telegram group to a group chat of the hub as the core plugin telegram models it: what a message of
the hub becomes in the group, what a message of the group becomes on the hub, a run's progress, the reactions that
go out, and the pace a group gets. Pure functions on the standard library; ``bridge`` holds the I/O, and
``docs/telegram-plugin.md`` the design.

Out to the group, a message is HTML within MAX_TEXT_CHARS (``outbound``): its author first, then its markdown as
Telegram's HTML takes it: a fenced block or a table becomes ``<pre>`` (a table with its columns padded, since
Telegram has no tables), inline code ``<code>``, ``**bold**`` and a heading ``<b>``, an http(s) link ``<a>``, the
rest escaped. A message cut to fit ends with a link to it on the hub, kept whole. The files attached to it go as
what ``file_method`` names: a JPEG, PNG or WebP within MAX_PHOTO_BYTES as a photo, any file within
MAX_DOCUMENT_BYTES as a document; a larger one stays on the hub, named in the message with a link to it
(``outbound``, ``caption``). A run's progress is one line (``progress_text``) that the bridge edits as the run moves,
and while its agent is at work (TYPING_STATES) the bot shows as typing in the group (``typing``, ``at_work``).
Of the reactions of the hub only the agent's ✅ and ❌ go out (REACTIONS); a bot's reaction is one of the emoji
Telegram allows, and that list has neither, so they go as 👍 and 👎.

In from the group (``inbound_text``), ``@<bot>`` becomes the mention of the chat's agent and ``@<username>`` of a
Telegram account linked to the hub the mention of its member's login, as the hub reads mentions.

Another bot of the group that a hub admin linked to a member speaks for that member, and the turns of bots in one
thread are bounded (``thread_of``, ``chain``, ``spoke``, ``bot_spoke``): a thread takes at most ``bot_turn_limit``
messages of bots after a person last wrote in it, MAX_BOT_TURNS unless the group set another bound with
``/botturns`` (``with_bot_turns``, ``bot_turns_arg``), each marked with its turn (``turn_marked``); the next ends the
chain (``ended``), the group told once (CHAIN_ENDED), and bots are not heard there again until a person writes. A
group that turned the bound off (``/botturns off``) lets its bots take turns until one of them stops. ``/stopbots``
ends every chain the bridge keeps at once (``all_ended``), and a message of the hub with a line ``/stopbots`` alone
ends the chain of its thread (``stops_bots``, ``without_stop``): the chat's agent stops a back-and-forth it sees going
nowhere. A bot's reply to one of the bridge's own notices on the turns of bots (``noticed``) is not heard either.

A group gets at most GROUP_MESSAGES messages in GROUP_SECONDS, besides one a second in one chat and 30 a second
overall that the Bot FAQ asks for (``Pace``).
"""

from __future__ import annotations

import html
import re
from collections import deque
from collections.abc import Callable, Mapping, Sequence

from . import model as telegram

GROUP_MESSAGES, GROUP_SECONDS = 20, 60.0  # Telegram's bound on a bot's messages to one group
GROUP_TYPES = frozenset({"group", "supergroup"})
GROUP_INBOUND_UPDATES = 30  # the updates the webhook takes from one group in INBOUND_SECONDS: a group talks more
TELEGRAM_DOWNLOAD_BYTES = 20 * 1024 * 1024  # what a bot may fetch from Telegram (getFile)
CHECK, CROSS = "✅", "❌"  # the hub's reactions of a run that ended (evo_agents.hub.chats)
REACTIONS = {CHECK: "\U0001f44d", CROSS: "\U0001f44e"}  # what the agent's reaction is in the group
KEEP_IDS = 200  # the hub's messages whose group message the bridge remembers (reactions, progress, dedup)
KEEP_RUNS = 30  # the runs whose progress message it remembers
TYPING_STATES = frozenset({"leased", "running", "interactive"})  # a run whose agent is at work: the bot shows typing
KEEP_TOLD = 200  # the senders it told how to link
MAX_BOT_TURNS = 4  # the messages of bots one thread takes after a person last wrote there, unless the group sets more
MAX_SET_BOT_TURNS = 1000  # the largest bound ``/botturns <n>`` sets; ``/botturns off`` sets none
NO_BOUND = 0  # what the state keeps for a group that turned the bound off
KEEP_THREADS = 100  # the group's messages whose thread of the hub the bridge remembers
KEEP_CHAINS = 30  # the threads whose turns of bots it remembers
KEEP_BOTS = 20  # the linked bots whose latest group message it remembers
KEEP_NOTICES = 20  # the bridge's own notices on the turns of bots, whose replies by bots it does not hear
# a line of a hub message that stops the bots of its thread: ``/stopbots`` alone, maybe as code or bold
STOP_LINE = re.compile(r"^[ \t]*[`*_]*/stopbots(?:@[A-Za-z0-9_]{1,64})?[`*_]*[ \t]*$", re.IGNORECASE | re.MULTILINE)
TURN_MARK = "[turn {turn}/{limit}] "
TURN_MARK_UNBOUNDED = "[turn {turn}] "
# what a bot that streams its answer puts at the end of the message it is still editing (Hermes: " ▉")
STREAMING_TAILS = ("▉", "▊", "▋", "▌", "▍", "▎", "▏", "█")
STATUS_PATTERNS_KEY = "bot_status_patterns"  # the key of the plugin's config: the status lines of linked bots
MAX_STATUS_PATTERNS = 20  # the patterns the bridge reads across every project's config
MAX_STATUS_PATTERN_CHARS = 200  # the longest pattern it compiles
CHAIN_ENDED = (
    "This thread had its {limit} turns between bots, so the hub takes no more of theirs here. "
    "{opener}A message of a person in the thread gives them {limit} more."
)
BOT_TURNS_BOUND = (
    "Bots take at most {limit} turns in one thread after a person last wrote there. "
    "An admin of this group, or someone linked to the hub, changes it with /botturns <n> or /botturns off."
)
BOT_TURNS_OFF = (
    "Bots take turns in a thread without a bound here, until one of them stops. /botturns {limit} puts the bound back, "
    "/stopbots stops them now."
)
BOTS_STOPPED = (
    "The bots stop here: the hub takes no more of their messages in the threads of this group, each until a person "
    "writes in it."
)
THREAD_STOPPED = (
    "🛑 The bots stop here: the hub takes no more of their messages in this thread until a person writes in it."
)
CUT_TAIL = '\n\n<a href="{url}">Read the rest on the hub</a>'
FILES_ON_HUB = "(a file, on the hub)"
OPEN_TAIL = '\n<a href="{url}">Open it on the hub</a>'
LEFT_OUT = "Too large for Telegram, on the hub: {names}"
LEFT_OUT_CHARS = 300  # the names of the files left out, cut to this
PROGRESS_WORDS = {
    "queued": "waits for a worker",
    "leased": "picked up",
    "running": "working",
    "interactive": "working",
    "verifying": "checking its work",
    "waiting": "waits for an answer",
    "review": "in review",
    "parked": "parked",
    "done": "done",
    "failed": "failed",
    "lost": "lost, tried again",
    "cancelled": "cancelled",
}

_FENCE = re.compile(r"^```[^\n`]*\n(.*?)^```[ \t]*$", re.DOTALL | re.MULTILINE)
_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")
_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_BOLD = re.compile(r"\*\*([^*\n]+)\*\*")
_LINK = re.compile(r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)")
_HEADING = re.compile(r"^#{1,6}\s+(.+)$", re.MULTILINE)
_BULLET = re.compile(r"^(\s*)[-*]\s+", re.MULTILINE)
_USERNAME = re.compile(r"(?<![\w@./-])@([A-Za-z0-9_]{1,64})")  # what a mention in a Telegram message looks like
_ADDRESSED = re.compile(r"\s*@([A-Za-z0-9_]{1,64})")  # a message that opens with a mention is addressed to it


# Out to the group


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def table_text(lines: list[str]) -> str:
    """A markdown table as text of padded columns, its rule a line of dashes."""
    rows = [_cells(line) for line in lines if not _TABLE_RULE.fullmatch(line)]
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]
    sizes = [max(len(row[column]) for row in rows) for column in range(width)]
    out = [" | ".join(cell.ljust(size) for cell, size in zip(row, sizes, strict=True)).rstrip() for row in rows]
    if len(out) > 1:
        out.insert(1, "-+-".join("-" * size for size in sizes))
    return "\n".join(out)


def _inline(text: str) -> str:
    """One line of markdown, not in a block, as escaped HTML with code, bold and links."""
    pieces, last = [], 0
    for found in _INLINE_CODE.finditer(text):
        pieces.append(_styled(text[last : found.start()]))
        pieces.append(f"<code>{telegram.escape(found[1])}</code>")
        last = found.end()
    pieces.append(_styled(text[last:]))
    return "".join(pieces)


def _styled(text: str) -> str:
    out, last = [], 0
    for found in _LINK.finditer(text):
        out.append(_bold(text[last : found.start()]))
        url = html.escape(found[2], quote=True)
        out.append(f'<a href="{url}">{_bold(found[1])}</a>')
        last = found.end()
    out.append(_bold(text[last:]))
    return "".join(out)


def _bold(text: str) -> str:
    escaped = telegram.escape(text)
    return _BOLD.sub(lambda found: f"<b>{found[1]}</b>", escaped)


def _prose(text: str) -> str:
    """Markdown outside fenced blocks: tables to ``<pre>``, headings bold, bullets as such, the rest inline."""
    lines, out, index = text.split("\n"), [], 0
    while index < len(lines):
        line = lines[index]
        if _TABLE_ROW.fullmatch(line) and index + 1 < len(lines) and _TABLE_RULE.fullmatch(lines[index + 1]):
            end = index + 2
            while end < len(lines) and _TABLE_ROW.fullmatch(lines[end]):
                end += 1
            out.append(f"<pre>{telegram.escape(table_text(lines[index:end]))}</pre>")
            index = end
            continue
        heading = _HEADING.fullmatch(line)
        if heading:
            out.append(f"<b>{_inline(heading[1].strip())}</b>")
        else:
            out.append(_inline(_BULLET.sub(lambda found: f"{found[1]}• ", line)))
        index += 1
    return "\n".join(out)


def markdown_html(text: str) -> str:
    """Markdown ``text`` as Telegram's HTML takes it."""
    out, last = [], 0
    for found in _FENCE.finditer(text):
        out.append(_prose(text[last : found.start()]))
        out.append(f"<pre>{telegram.escape(found[1].rstrip(chr(10)))}</pre>")
        last = found.end()
    out.append(_prose(text[last:]))
    return "".join(out).strip()


def author_line(author_kind: str, author: str | None) -> str:
    if author_kind == "agent" and author:
        return f"<b>{telegram.escape(author)}</b> (agent)"
    if author_kind == "person" and author:
        return f"<b>{telegram.escape(author)}</b>"
    return "<b>hub</b>"


def file_method(media_type: str, size: int) -> str | None:
    """The Bot API method a file of ``media_type`` and ``size`` bytes goes to the group with: sendPhoto, sendDocument,
    or None for one larger than a bot uploads, which stays on the hub."""
    if media_type in telegram.PHOTO_TYPES and 0 < size <= telegram.MAX_PHOTO_BYTES:
        return "sendPhoto"
    if 0 < size <= telegram.MAX_DOCUMENT_BYTES:
        return "sendDocument"
    return None


def _tail(url: str | None, left_out: Sequence[str]) -> str:
    """The end of a message that names the files left on the hub and links to it there."""
    tail = ""
    if left_out:
        names = telegram.clip(", ".join(telegram.upload_name(name) for name in left_out), LEFT_OUT_CHARS)
        tail = "\n" + telegram.escape(LEFT_OUT.format(names=names))
    if url:
        tail += OPEN_TAIL.format(url=html.escape(url, quote=True))
    return tail


def outbound(author_kind: str, author: str | None, body: str, url: str | None, left_out: Sequence[str] = ()) -> str:
    """A message of the hub as the group reads it: its author, then its body as HTML, within MAX_TEXT_CHARS; when cut,
    or when it is a file alone, it ends with a link to it on the hub (``url``). The files too large for Telegram
    (``left_out``) are named before that link."""
    head = author_line(author_kind, author)
    shown = markdown_html(body) if body.strip() else telegram.escape(FILES_ON_HUB)
    whole = f"{head}\n{shown}"
    if not body.strip() or left_out:
        return telegram.fit(whole, _tail(url, left_out))
    if len(whole) <= telegram.MAX_TEXT_CHARS:
        return whole
    tail = CUT_TAIL.format(url=html.escape(url, quote=True)) if url else ""
    return telegram.fit(whole, tail)


def caption(author_kind: str, author: str | None, url: str | None, left_out: Sequence[str] = ()) -> str:
    """The caption of the first file of a message that is files alone: its author, and the files left on the hub
    with a link to it, within MAX_CAPTION_CHARS."""
    head = author_line(author_kind, author)
    if not left_out:
        return head
    return telegram.fit(head, _tail(url, left_out), telegram.MAX_CAPTION_CHARS)


def pending_files(state: Mapping, message_id: int, file_ids: Sequence[int]) -> dict:
    """``state`` with the files of the hub's ``message_id`` still to go out (``file_ids``), none when empty."""
    kept = {key: value for key, value in (state.get("files") or {}).items() if key != str(message_id)}
    if file_ids:
        kept[str(message_id)] = list(file_ids)
    return {**state, "files": dict(list(kept.items())[-KEEP_IDS:])}


def plain(text: str) -> str:
    """HTML this module built as plain text, for a group that refused it as HTML."""
    return telegram.clip(html.unescape(re.sub(r"<[^<>]*>", "", text)), telegram.MAX_TEXT_CHARS)


def progress_text(run_id: int, state: str) -> str:
    word = PROGRESS_WORDS.get(state, state)
    return f"Run #{run_id}: {telegram.escape(word)}"


def at_work(state: Mapping, now: float) -> list[str]:
    """The runs the bridge's ``state`` keeps at work (``typing``: run id to the time it stops showing, epoch
    seconds), whose time has not run out at ``now``."""
    kept = state.get("typing")
    if not isinstance(kept, Mapping):
        return []
    return [run for run, until in kept.items() if isinstance(until, (int, float)) and until > now]


def typing(state: Mapping, run_id: int, until: float | None, now: float) -> dict:
    """``state`` with run ``run_id`` at work until ``until`` in ``typing``, or out of it when ``until`` is None; the
    runs whose time ran out at ``now`` are left out, and the key itself once it holds none."""
    kept = state.get("typing") if isinstance(state.get("typing"), Mapping) else {}
    runs = {run: kept[run] for run in at_work(state, now) if run != str(run_id)}
    if until is not None:
        runs[str(run_id)] = until
    found = {key: value for key, value in state.items() if key != "typing"}
    return {**found, "typing": dict(list(runs.items())[-KEEP_RUNS:])} if runs else found


def reaction(emoji: str) -> str | None:
    """What the hub's reaction ``emoji`` is in the group, or None for one that does not go out."""
    return REACTIONS.get(emoji)


# In from the group


def usernames(text: str) -> list[str]:
    """The Telegram usernames ``text`` mentions, in order, once each."""
    seen: dict[str, None] = {}
    for found in _USERNAME.finditer(text):
        seen.setdefault(found[1], None)
    return list(seen)


def inbound_text(text: str, bot: str | None, agent: str | None, logins: Mapping[str, str]) -> str:
    """``text`` of the group as the hub reads it: ``@<bot>`` the mention of ``agent`` (left out without one), and
    ``@<username>`` of ``logins`` the mention of its login; other mentions stay as they are."""

    def swap(found: re.Match) -> str:
        name = found[1]
        if bot and name.lower() == bot.lower():
            return f"@{agent}" if agent else ""
        login = logins.get(name) or logins.get(name.lower())
        return f"@{login}" if login else found[0]

    return re.sub(r"[ \t]{2,}", " ", _USERNAME.sub(swap, text)).strip()


def file_of(message: Mapping) -> dict | None:
    """The file a group's message carries, as {id, name, media_type, size}: its largest photo or its document; None
    without one."""
    photos = message.get("photo")
    if isinstance(photos, list) and photos:
        largest = photos[-1] if isinstance(photos[-1], dict) else {}
        if isinstance(largest.get("file_id"), str):
            name = f"photo-{message.get('message_id')}.jpg"
            return {
                "id": largest["file_id"],
                "name": name,
                "media_type": "image/jpeg",
                "size": largest.get("file_size"),
            }
    document = message.get("document")
    if isinstance(document, dict) and isinstance(document.get("file_id"), str):
        name = document.get("file_name") if isinstance(document.get("file_name"), str) else None
        media = document.get("mime_type") if isinstance(document.get("mime_type"), str) else None
        size = document.get("file_size")
        return {
            "id": document["file_id"],
            "name": name or f"file-{message.get('message_id')}",
            "media_type": media,
            "size": size,
        }
    return None


# What the bridge keeps


def remembered(state: Mapping, key: str, items: Mapping, keep: int) -> dict:
    """``state`` with ``items`` added to its map ``key``, keeping the last ``keep``."""
    kept = dict(state.get(key) or {})
    for name, value in items.items():
        kept.pop(str(name), None)
        kept[str(name)] = value
    return {**state, key: dict(list(kept.items())[-keep:])}


def told(state: Mapping, user_id: int) -> dict:
    """``state`` with ``user_id`` among the senders told how to link."""
    kept = [user for user in state.get("told") or [] if user != user_id]
    return {**state, "told": [*kept, user_id][-KEEP_TOLD:]}


# The turns of bots in a thread


def thread_of(state: Mapping, group_message_id: int | None) -> int | None:
    """The thread of the hub (its root's id) the group's message ``group_message_id`` is in, when the bridge knows."""
    if group_message_id is None:
        return None
    found = (state.get("threads") or {}).get(str(group_message_id))
    return found if isinstance(found, int) and not isinstance(found, bool) else None


def threaded(state: Mapping, group_message_id: int, root: int) -> dict:
    """``state`` with the group's message ``group_message_id`` in thread ``root``."""
    return remembered(state, "threads", {group_message_id: root}, KEEP_THREADS)


def chain(state: Mapping, root: int | None) -> tuple[int, str | None, bool]:
    """(the turns of bots, who opened it, whether it ended) of the chain of thread ``root``: (0, None, False) for one
    the bridge does not know."""
    found = (state.get("chains") or {}).get(str(root)) if root is not None else None
    if not isinstance(found, list) or len(found) != 3:
        return 0, None, False
    turns, opener, ended = found
    turns = turns if isinstance(turns, int) and not isinstance(turns, bool) and turns >= 0 else 0
    return turns, opener if isinstance(opener, str) else None, ended is True


def _chained(state: Mapping, root: int, turns: int, opener: str | None, ended: bool) -> dict:
    return remembered(state, "chains", {root: [turns, opener, ended]}, KEEP_CHAINS)


def spoke(state: Mapping, root: int, opener: str) -> dict:
    """``state`` after a person, ``opener``, wrote in thread ``root``: its bots have their turns again, and the
    agent's next answer there replies to the thread again, not to a bot."""
    kept = dict(state.get("bot_last") or {})
    kept.pop(str(root), None)
    return _chained({**state, "bot_last": kept}, root, 0, opener[:64], False)


def bot_spoke(state: Mapping, root: int, group_message_id: int | None = None) -> dict:
    """``state`` after a bot took a turn in thread ``root`` with the group's message ``group_message_id``: the agent's
    next answer there replies to that message, so the bot gets it whatever its mode (``bot_last``)."""
    turns, opener, ended = chain(state, root)
    state = _chained(state, root, turns + 1, opener, ended)
    if group_message_id is not None:
        state = remembered(state, "bot_last", {root: group_message_id}, KEEP_CHAINS)
    return state


def bot_last(state: Mapping, root: int | None) -> int | None:
    """The group's message of the bot that spoke last in thread ``root`` since a person did, or None."""
    found = (state.get("bot_last") or {}).get(str(root)) if root is not None else None
    return found if isinstance(found, int) and not isinstance(found, bool) else None


def bot_said(state: Mapping, username: object, group_message_id: int) -> dict:
    """``state`` with the group's message ``group_message_id`` the latest of the linked bot ``@username``: a message of
    the hub that names that bot replies to it (``named_bot``)."""
    if not isinstance(username, str) or not username:
        return dict(state)
    return remembered(state, "bot_latest", {username.lower(): group_message_id}, KEEP_BOTS)


def a_bots_message(state: Mapping, group_message_id: int | None) -> bool:
    """Whether the group's message ``group_message_id`` is one a linked bot sent that came in."""
    return group_message_id is not None and group_message_id in (state.get("bots") or {}).values()


def named_bot(state: Mapping, body: str) -> int | None:
    """The latest group message of the linked bot ``body`` opens with as ``@<username>``, or None: a bot sees another
    bot's reply to its own message in any mode, so the hub's message addressed to it gets to it. A bot named further
    on is talked about, not to, and is not sent the message."""
    found = _ADDRESSED.match(body)
    latest = (state.get("bot_latest") or {}).get(found[1].lower()) if found else None
    return latest if isinstance(latest, int) and not isinstance(latest, bool) else None


def ended(state: Mapping, root: int) -> dict:
    """``state`` with the chain of thread ``root`` ended: no bot is heard there until a person writes."""
    turns, opener, _ = chain(state, root)
    return _chained(state, root, turns, opener, True)


def all_ended(state: Mapping) -> dict:
    """``state`` with the chain of every thread it knows ended, the last KEEP_CHAINS of them: no bot is heard in those
    threads until a person writes in one (``/stopbots``)."""
    roots = [*(state.get("chains") or {}), *(state.get("threads") or {}).values()]
    for root in dict.fromkeys(int(root) for root in roots if str(root).lstrip("-").isdigit()):
        turns, opener, _ = chain(state, root)
        state = _chained(state, root, turns, opener, True)
    return dict(state)


def stops_bots(body: str) -> bool:
    """Whether a message of the hub stops the bots of its thread: it has a line that is ``/stopbots`` alone."""
    return STOP_LINE.search(body or "") is not None


def without_stop(body: str) -> str:
    """``body`` as the group reads it once it stopped the bots: its ``/stopbots`` lines out, THREAD_STOPPED at its end."""
    kept = re.sub(r"\n{3,}", "\n\n", STOP_LINE.sub("", body or "")).strip()
    return f"{kept}\n\n{THREAD_STOPPED}" if kept else THREAD_STOPPED


def noticed(state: Mapping, group_message_id: int) -> dict:
    """``state`` with the group's message ``group_message_id`` among the bridge's notices on the turns of bots."""
    return remembered(state, "notices", {group_message_id: 1}, KEEP_NOTICES)


def a_notice(state: Mapping, group_message_id: int | None) -> bool:
    """Whether the group's message ``group_message_id`` is one of the bridge's notices on the turns of bots."""
    return group_message_id is not None and str(group_message_id) in (state.get("notices") or {})


def streaming(text: str) -> bool:
    """Whether a bot's ``text`` is an answer it is still writing: it ends with a cursor of STREAMING_TAILS, which the
    bot's last edit takes off. Such a message is held, not carried, until that edit."""
    return text.rstrip().endswith(STREAMING_TAILS)


def status_patterns(configs: Sequence[Mapping]) -> tuple[re.Pattern, ...]:
    """The patterns of ``STATUS_PATTERNS_KEY`` in each of ``configs`` (the plugin's config in each project that enables
    it), compiled, each once, in their order: at most MAX_STATUS_PATTERNS, each within MAX_STATUS_PATTERN_CHARS. A
    pattern that is not a string or does not compile is left out, so one bad entry does not stop the others."""
    found: dict[str, re.Pattern] = {}
    for config in configs:
        listed = config.get(STATUS_PATTERNS_KEY)
        for pattern in listed if isinstance(listed, list | tuple) else ():
            if len(found) >= MAX_STATUS_PATTERNS:
                return tuple(found.values())
            if not isinstance(pattern, str) or not pattern or len(pattern) > MAX_STATUS_PATTERN_CHARS:
                continue
            if pattern in found:
                continue
            try:
                found[pattern] = re.compile(pattern, re.DOTALL)
            except re.error:
                continue
    return tuple(found.values())


def status_line(text: str, patterns: Sequence[re.Pattern]) -> int | None:
    """The index in ``patterns`` of the first one the whole of a linked bot's ``text`` matches (its surrounding blanks
    aside, a dot matching across lines): a status line of the bot's gateway, which stays out of the hub. None when no
    pattern matches the whole text, or the text is blank."""
    stripped = text.strip()
    if not stripped:
        return None
    for index, pattern in enumerate(patterns):
        if pattern.fullmatch(stripped) is not None:
            return index
    return None


def bot_turn_limit(state: Mapping) -> int | None:
    """The turns of bots one thread of the bridge takes after a person last wrote there: what ``/botturns`` set, or
    MAX_BOT_TURNS; None when the group turned the bound off."""
    found = state.get("bot_turns")
    if not isinstance(found, int) or isinstance(found, bool) or found < 0 or found > MAX_SET_BOT_TURNS:
        return MAX_BOT_TURNS
    return None if found == NO_BOUND else found


def bot_turns_arg(arg: str | None) -> int | None:
    """The bound the argument of ``/botturns`` sets: a number of turns, NO_BOUND for ``off``, or None for no argument
    or one the command does not take."""
    if arg is None:
        return None
    word = arg.strip().lower()
    if word in ("off", "none", "unlimited"):  # not "0": who writes no turns means the bots to stop (/stopbots)
        return NO_BOUND
    if word.isdigit() and 1 <= int(word) <= MAX_SET_BOT_TURNS:
        return int(word)
    return None


def with_bot_turns(state: Mapping, limit: int) -> dict:
    """``state`` with the bound ``limit`` (NO_BOUND: none) on the turns of bots, and every chain counted again from
    nought, who opened it kept: a thread whose chain ended takes its bots again."""
    chains = {}
    for root, found in (state.get("chains") or {}).items():
        opener = found[1] if isinstance(found, list) and len(found) == 3 and isinstance(found[1], str) else None
        chains[str(root)] = [0, opener, False]
    return {**state, "bot_turns": limit, "chains": chains}


def bot_turns_said(limit: int | None) -> str:
    """What the group is told of the bound ``limit`` (None: none) on the turns of bots."""
    return BOT_TURNS_OFF.format(limit=MAX_BOT_TURNS) if limit is None else BOT_TURNS_BOUND.format(limit=limit)


def turn_marked(text: str, turn: int, limit: int | None = MAX_BOT_TURNS) -> str:
    """A bot's ``text`` with its turn in the thread before it, out of ``limit`` when the turns are bounded."""
    if limit is None:
        return TURN_MARK_UNBOUNDED.format(turn=turn) + text
    return TURN_MARK.format(turn=turn, limit=limit) + text


def chain_ended(opener: str | None, limit: int = MAX_BOT_TURNS) -> str:
    """What the group is told once when a thread's bots had their ``limit`` turns: who opened the chain, when the
    bridge knows."""
    return CHAIN_ENDED.format(limit=limit, opener=f"{opener}: " if opener else "")


# The pace of a group


class Pace:
    """At most GROUP_MESSAGES in GROUP_SECONDS to one group, one a second to one chat and 30 a second overall."""

    MAX_CHATS = 10_000

    def __init__(self, clock: Callable[[], float]):
        self.clock = clock
        self._sent: dict[int, deque[float]] = {}
        self._recent: deque[float] = deque(maxlen=telegram.MESSAGES_PER_SECOND)

    def wait(self, chat_id: int) -> float:
        """How long the next message to ``chat_id`` waits; 0 when it may go now."""
        now = self.clock()
        sent = self._sent.get(chat_id) or deque()
        while sent and now - sent[0] >= GROUP_SECONDS:
            sent.popleft()
        waits = [0.0]
        if len(sent) >= GROUP_MESSAGES:
            waits.append(sent[0] + GROUP_SECONDS - now)
        if sent:
            waits.append(sent[-1] + telegram.CHAT_INTERVAL_SECONDS - now)
        if len(self._recent) == self._recent.maxlen:
            waits.append(self._recent[0] + 1.0 - now)
        return max(waits)

    def took(self, chat_id: int) -> None:
        """A message went to ``chat_id`` now."""
        now = self.clock()
        if len(self._sent) > self.MAX_CHATS:
            self._sent = {key: sent for key, sent in self._sent.items() if sent and now - sent[-1] < GROUP_SECONDS}
        sent = self._sent.setdefault(chat_id, deque())
        while sent and now - sent[0] >= GROUP_SECONDS:
            sent.popleft()
        sent.append(now)
        self._recent.append(now)
