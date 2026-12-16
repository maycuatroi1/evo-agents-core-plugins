"""Who learns of an incident's change: the admins' notice and the on-call agent in the change's transaction, then the
mail it leaves due, sent once allowed (one per incident in 30 minutes unless its level changes or it resolves, 20 per
site in an hour) and tried again by the next tick of the job when Mailgun fails."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.engine import Row
from sqlalchemy.ext.asyncio import AsyncConnection

from evo_agents.hub.server import core_plugin_api as hub
from evo_core_plugins.ops import agent, incidents, mail, notices, tables, words
from evo_core_plugins.ops.settings import Config

log = logging.getLogger(__name__)

MAIL_EVERY = timedelta(minutes=30)
MAILS_PER_SITE_HOUR = 20
REMIND_EVERY = timedelta(minutes=30)
TOLD = ("opened", "reopened", "escalated")
WEIGHT = {"reminder": 0, "escalated": 1, "opened": 2, "reopened": 2, "resolved": 3}

Begin = Callable[[], AbstractAsyncContextManager[AsyncConnection]]
i, e = tables.incidents, tables.events


def due(current: str | None, change: str) -> str:
    if current is None or change == "resolved" or current == "resolved":
        return change
    return current if WEIGHT[current] >= WEIGHT[change] else change


async def announce(
    conn: AsyncConnection, project: str, config: Config, changes: incidents.Changes, now: datetime
) -> None:
    for touched in changes:
        if not touched.changes:
            continue
        row = await incidents.by_id(conn, touched.id, lock=True)
        if row.severity == "none":
            continue
        for change in touched.changes:
            await notices.tell(conn, project, row, change, now)
        values: dict = {"mail_due": row.mail_due, "mail_due_at": now}
        for change in touched.changes:
            values["mail_due"] = due(values["mail_due"], change)
        if any(change in TOLD for change in touched.changes):
            values["told_at"] = now
        await conn.execute(update(i).where(i.c.id == row.id).values(**values))
        await agent.consider(conn, project, config, await incidents.by_id(conn, row.id), now)


async def remind(conn: AsyncConnection, project: str, project_id: int, now: datetime) -> list[str]:
    waiting = (
        select(i)
        .where(
            i.c.project_id == project_id,
            i.c.state == incidents.OPEN,
            i.c.severity == "critical",
            func.coalesce(i.c.told_at, i.c.opened_at) <= now - REMIND_EVERY,
        )
        .order_by(i.c.id)
        .with_for_update(skip_locked=True)
    )
    reminded = []
    for row in (await conn.execute(waiting)).all():
        await notices.tell(conn, project, row, "reminder", now)
        values = {"told_at": now, "mail_due": due(row.mail_due, "reminder"), "mail_due_at": now}
        await conn.execute(update(i).where(i.c.id == row.id).values(**values))
        reminded.append(incidents.ref(row.number))
    return reminded


async def _site_mails(conn: AsyncConnection, row: Row, now: datetime) -> int:
    query = (
        select(func.count())
        .select_from(e.join(i, i.c.id == e.c.incident_id))
        .where(
            i.c.project_id == row.project_id,
            i.c.site == row.site,
            e.c.kind == "email",
            e.c.at > now - timedelta(hours=1),
        )
    )
    return (await conn.execute(query)).scalar_one()


async def _verdict(conn: AsyncConnection, config: Config, row: Row, now: datetime) -> str:
    if row.severity == "none" or not config.mails or not config.recipients(row.site):
        return "drop"
    if row.state == incidents.RESOLVED:
        if row.emailed_state == incidents.RESOLVED:
            return "drop"
    elif not (row.emailed_at is None or now - row.emailed_at >= MAIL_EVERY or row.severity != row.emailed_severity):
        return "wait"
    if await _site_mails(conn, row, now) >= MAILS_PER_SITE_HOUR:
        return "wait"
    return "send"


def _change(row: Row) -> str:
    if row.state == incidents.RESOLVED:
        return "resolved"
    return row.mail_due if row.mail_due in words.HEADLINE and row.mail_due != "resolved" else "opened"


async def due_ids(conn: AsyncConnection, project_id: int, ids: list[int] | None = None) -> list[int]:
    query = (
        select(i.c.id).where(i.c.project_id == project_id, i.c.mail_due.is_not(None)).order_by(i.c.mail_due_at, i.c.id)
    )
    if ids is not None:
        query = query.where(i.c.id.in_(ids))
    return list((await conn.execute(query)).scalars().all())


async def deliver(
    begin: Begin,
    project: str,
    config: Config,
    hub_config,
    ids: list[int],
    *,
    now: datetime,
    deadline: float | None = None,
) -> dict:
    done = {"sent": 0, "failed": 0, "waiting": 0}
    for incident_id in ids:
        if deadline is not None and time.monotonic() > deadline:
            break
        async with begin() as conn:
            query = select(i).where(i.c.id == incident_id, i.c.mail_due.is_not(None)).with_for_update(skip_locked=True)
            row = (await conn.execute(query)).first()
            if row is None:
                continue
            verdict = await _verdict(conn, config, row, now)
            if verdict == "drop":
                await conn.execute(update(i).where(i.c.id == row.id).values(mail_due=None, mail_due_at=None))
                continue
            if verdict == "wait":
                done["waiting"] += 1
                continue
            change, to = _change(row), config.recipients(row.site)
            ref = incidents.ref(row.number)
            url = hub.web_url(hub_config, notices.page_link(project, ref))
            subject = words.subject(change, row.severity, row.site, row.alertname, row.service)
            try:
                await mail.send(config, to, subject, mail.text_of(row, change, url, now))
            except mail.MailError as exc:
                log.warning("ops mail not sent", extra={"project": project, "incident": ref, "why": str(exc)})
                done["failed"] += 1
                continue
            sent = {"mail_due": None, "mail_due_at": None, "emailed_at": now, "emailed_severity": row.severity}
            await conn.execute(update(i).where(i.c.id == row.id).values(**sent, emailed_state=row.state))
            body = f"Đã gửi email tới {len(to)} địa chỉ: {words.HEADLINE[change]}"
            await incidents.event(conn, row.id, "email", "hub", body, at=now)
            done["sent"] += 1
    return done


__all__ = ["MAIL_EVERY", "MAILS_PER_SITE_HOUR", "REMIND_EVERY", "announce", "deliver", "due", "due_ids", "remind"]
