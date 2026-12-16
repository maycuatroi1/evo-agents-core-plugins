"""The notices of ops to the project's admins: ``ops_incident`` when an incident opens, escalates, reopens, resolves or
waits unacknowledged, ``ops_needs_human`` when the on-call agent cannot go on."""

from __future__ import annotations

import logging
from datetime import datetime
from urllib.parse import quote

from sqlalchemy.engine import Row
from sqlalchemy.ext.asyncio import AsyncConnection

from evo_agents.hub.server import core_plugin_api as hub
from evo_core_plugins.ops import incidents, words
from evo_core_plugins.ops.settings import handle

log = logging.getLogger(__name__)

INCIDENT, NEEDS_HUMAN = "ops_incident", "ops_needs_human"
NOTICE_KINDS = (
    (INCIDENT, "An incident of a site opened, escalated, reopened, resolved or waits", "now"),
    (NEEDS_HUMAN, "The on-call agent needs a person for an incident", "now"),
)


def page_link(project: str, ref: str | None = None) -> str:
    base = f"/p/{quote(project, safe='')}/x/ops/incidents"
    return f"{base}/{ref}" if ref else base


async def admins(conn: AsyncConnection, project: str) -> list[int]:
    return [grant.user_id for grant in await hub.read_grants(conn, handle(), project) if grant.role == "admin"]


def _body(row: Row) -> str:
    lines = [f"Mức: {words.level(row.severity)}"]
    if row.instance:
        lines.append(f"Máy: {row.instance}")
    if row.summary:
        lines.append(f"Tóm tắt: {row.summary}")
    return "\n".join(lines)


async def _send(conn: AsyncConnection, project: str, kind: str, row: Row, title: str, body: str, event: str) -> int:
    users = await admins(conn, project)
    if not users:
        log.warning("ops has no admin to tell", extra={"project": project, "incident": incidents.ref(row.number)})
        return 0
    ref = incidents.ref(row.number)
    details = {"ref": ref, "site": row.site, "event": event, "severity": row.severity, "state": row.state}
    try:
        async with conn.begin_nested():
            sent = await hub.notify(
                conn,
                handle(),
                project,
                kind,
                users=users,
                title=title[:200],
                body=body,
                link=page_link(project, ref),
                details={**details, hub.NOTICE_GROUP: ref},
            )
    except (hub.Refused, ValueError) as exc:
        log.warning("ops notice not sent", extra={"project": project, "incident": ref, "why": str(exc)[:200]})
        return 0
    return len(sent)


async def tell(conn: AsyncConnection, project: str, row: Row, change: str, now: datetime) -> int:
    ref = incidents.ref(row.number)
    head = words.HEADLINE[change]
    subject = words.subject(change, row.severity, row.site, row.alertname, row.service)
    told = await _send(conn, project, INCIDENT, row, f"{ref} {subject}", _body(row), change)
    if told:
        await incidents.event(conn, row.id, "notice", "hub", f"Đã báo {told} quản trị viên: {head}", at=now)
    return told


async def needs_human(conn: AsyncConnection, project: str, row: Row, why: str, now: datetime) -> int:
    ref = incidents.ref(row.number)
    title = f"{ref} cần người: {words.what(row.site, row.alertname, row.service)}"
    told = await _send(conn, project, NEEDS_HUMAN, row, title, f"{why}\n{_body(row)}", "needs_human")
    if told:
        await incidents.event(conn, row.id, "notice", "hub", f"Đã báo {told} quản trị viên: cần người", at=now)
    return told


__all__ = ["INCIDENT", "NEEDS_HUMAN", "NOTICE_KINDS", "admins", "needs_human", "page_link", "tell"]
