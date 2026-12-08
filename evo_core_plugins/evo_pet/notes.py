"""What a notification of the hub becomes on a member's evo-pet: an evo-pet/1 note, keyed by what it is about so the
note of a decision is updated or closed in place once the decision settles."""

from __future__ import annotations

import re

from evo_agents.hub.server import core_plugin_api as hub

SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")
MAX_TITLE_CHARS = 200
MAX_BODY_CHARS = 4000
MAX_SOURCE_CHARS = 80
MAX_OPTIONS = 8
MAX_LABEL_CHARS = 80
MAX_CLOSE_CHARS = 500
ACTION_KINDS = frozenset(
    {"author_waiting", "run_failed", "merge_paused", "machine_stopped", "browser_needs_login", "chat_mention"}
)
DIGEST = "channel_digest"
DECISION_KEY = "hub-decision-{id}"
PROPOSAL_KEY = "hub-proposal-{id}"
NOTICE_KEY = "hub-notice-{id}"
DECISION_WAITS = "A decision of {project} waits for your answer"
PROPOSAL_WAITS = "A proposal of {project} waits for your answer"
NOTICE_KEPT_OFF = "A notice of {project}: {kind}"
KEPT_OFF = "Its project keeps what it asks off this channel: open it on the hub to read and answer it."
CLOSE_REASONS = {"answered": "answered_elsewhere", "cancelled": "cancelled", "expired": "expired"}
SETTLED = {
    "cancelled": "Decision #{id} was cancelled.",
    "expired": "Decision #{id} expired.",
}


def _cut(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def key_of(notification: hub.Outgoing) -> str:
    if notification.kind == "decision" and notification.decision_id is not None:
        return DECISION_KEY.format(id=notification.decision_id)
    if notification.kind == "proposal" and notification.proposal_id is not None:
        return PROPOSAL_KEY.format(id=notification.proposal_id)
    return NOTICE_KEY.format(id=notification.id)


def decision_of(key: str) -> int | None:
    prefix = DECISION_KEY.format(id="")
    tail = key[len(prefix) :] if isinstance(key, str) and key.startswith(prefix) else ""
    return int(tail) if tail.isdigit() and len(tail) < 19 else None


def _project(notification: hub.Outgoing) -> str:
    return notification.project or "the hub"


def _common(notification: hub.Outgoing, kind: str, title: str, link: str | None) -> dict:
    note = {"kind": kind, "key": key_of(notification), "title": _cut(title, MAX_TITLE_CHARS) or "Evo Agent Hub"}
    note["source"] = _cut(_project(notification), MAX_SOURCE_CHARS)
    if link and re.match(r"https?://", link):
        note["link"] = link
    return note


def options_of(decision: dict) -> tuple[list[dict], str | None]:
    options, recommended = [], None
    for item in decision.get("options") or []:
        key, label = item.get("key"), item.get("label") or item.get("key")
        if not isinstance(key, str) or not SLUG.fullmatch(key) or not isinstance(label, str) or not label.strip():
            continue
        options.append({"id": key, "label": _cut(label, MAX_LABEL_CHARS)})
        if item.get("recommended") and recommended is None:
            recommended = key
        if len(options) == MAX_OPTIONS:
            break
    return options, recommended


def decision_note(notification: hub.Outgoing, link: str | None, reply_url: str | None) -> dict:
    extra = notification.extra or {}
    decision = extra.get("decision") if not extra.get("restricted", True) else None
    if not isinstance(decision, dict):
        note = _common(notification, "do", DECISION_WAITS.format(project=_project(notification)), link)
        return note | {"body": KEPT_OFF, "urgent": True}
    note = _common(notification, "decide", decision.get("question") or notification.title, link)
    options, recommended = options_of(decision)
    lines = [f"Decision #{notification.decision_id} of {_project(notification)}"]
    if decision.get("run_title"):
        lines.append(f"Run: {decision['run_title']}")
    if decision.get("recommended_reason"):
        lines.append(f"Recommended: {decision['recommended_reason']}")
    note["body"] = _cut_lines("\n".join(lines))
    note["urgent"] = True
    if not options:
        return note | {"kind": "do"}
    note["options"] = options
    if recommended is not None:
        note["recommended"] = recommended
    if reply_url:
        note["reply"] = {"url": reply_url}
    return note


def _cut_lines(text: str) -> str:
    return text if len(text) <= MAX_BODY_CHARS else text[: MAX_BODY_CHARS - 1] + "…"


def proposal_note(notification: hub.Outgoing, link: str | None) -> dict:
    extra = notification.extra or {}
    proposal = extra.get("proposal") if not extra.get("restricted", True) else None
    if isinstance(proposal, dict) and proposal.get("state") == "open":
        title = proposal.get("title") or notification.title
        body = f"Proposal #{notification.proposal_id}, tier {proposal.get('tier')}, kind {proposal.get('kind')}"
    else:
        title, body = PROPOSAL_WAITS.format(project=_project(notification)), KEPT_OFF
    return _common(notification, "do", title, link) | {"body": body}


def notice_note(notification: hub.Outgoing, link: str | None) -> dict:
    extra = notification.extra or {}
    restricted = extra.get("restricted", True)
    digest = notification.notice_kind == DIGEST
    kind = "do" if notification.notice_kind in ACTION_KINDS else "fyi"
    if restricted:
        title = NOTICE_KEPT_OFF.format(project=_project(notification), kind=notification.notice_kind or "notice")
        note = _common(notification, kind, title, link) | {"body": KEPT_OFF}
    else:
        note = _common(notification, kind, notification.title or notification.notice_kind or "Notice", link)
        if notification.body:
            note["body"] = _cut_lines(notification.body)
    note["urgent"] = not digest
    return note


def note_of(notification: hub.Outgoing, link: str | None, reply_url: str | None) -> dict:
    if notification.kind == "decision":
        return decision_note(notification, link, reply_url)
    if notification.kind == "proposal":
        return proposal_note(notification, link)
    return notice_note(notification, link)


def settled_words(notification: hub.Outgoing, state: str) -> str:
    extra = notification.extra or {}
    decision = extra.get("decision") if not extra.get("restricted", True) else None
    if state != "answered":
        return SETTLED.get(state, "Decision #{id} closed.").format(id=notification.decision_id)
    if not isinstance(decision, dict):
        return f"Decision #{notification.decision_id} was answered on the hub."
    by, via = decision.get("answered_by") or "someone", decision.get("answered_via") or "the hub"
    label = decision.get("answer_label") or decision.get("answer_option")
    said = f"Answered by {by} on {via}"
    return _cut(f"{said}: {label}" if label else f"{said}, in words", MAX_CLOSE_CHARS)
