"""Each alert opens, updates, escalates, resolves or reopens the incident of its key (site, alertname, service,
instance), and every change goes on the incident's timeline."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Row
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from evo_core_plugins.ops import tables, words

REOPEN_WINDOW = timedelta(minutes=30)
WATCHDOG = "Watchdog"
FIRING, RESOLVED = "firing", "resolved"
OPEN, ACKNOWLEDGED, MITIGATED = "open", "acknowledged", "mitigated"
RANK = {"none": 0, "warning": 1, "critical": 2}
REF = re.compile(r"^OPS-([0-9]{1,9})$", re.IGNORECASE)
MAX_LABEL_CHARS = 300
MAX_SUMMARY_CHARS = 2000
OPENS = ("opened", "reopened")

i, a, e, s = tables.incidents, tables.alerts, tables.events, tables.sites


@dataclass(frozen=True)
class Alert:
    status: str
    alertname: str
    service: str
    instance: str
    severity: str
    fingerprint: str
    summary: str | None = None
    starts_at: datetime | None = None
    ends_at: datetime | None = None


@dataclass
class Touched:
    id: int
    number: int
    changes: list[str] = field(default_factory=list)

    @property
    def ref(self) -> str:
        return ref(self.number)


class Changes:
    def __init__(self):
        self.by_id: dict[int, Touched] = {}

    def add(self, incident_id: int, number: int, change: str | None = None) -> None:
        found = self.by_id.setdefault(incident_id, Touched(incident_id, number))
        if change is None or change in found.changes:
            return
        if change == "escalated" and any(c in OPENS for c in found.changes):
            return
        found.changes.append(change)

    def __iter__(self):
        return iter(self.by_id.values())

    @property
    def refs(self) -> list[str]:
        return [touched.ref for touched in self.by_id.values()]


def ref(number: int) -> str:
    return f"OPS-{number}"


def number_of(value: str) -> int | None:
    found = REF.match(value.strip()) if isinstance(value, str) else None
    return int(found[1]) if found else None


def level(value) -> str:
    text = str(value or "").strip().lower()
    if text in ("critical", "warning"):
        return text
    if text in ("none", "info"):
        return "none"
    return "warning"


def _text(value, limit: int = MAX_LABEL_CHARS) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def _time(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    text = re.sub(r"(\.\d{6})\d+", r"\1", value.strip()).replace("Z", "+00:00")
    try:
        found = datetime.fromisoformat(text)
    except ValueError:
        return None
    if found.year < 1971:
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def _fingerprint(labels: Mapping) -> str:
    return hashlib.sha256(json.dumps(labels, sort_keys=True, default=str).encode()).hexdigest()[:16]


def read_alerts(payload: Mapping) -> list[Alert]:
    items = payload.get("alerts")
    if not isinstance(items, list):
        return []
    common = payload.get("status") if payload.get("status") in (FIRING, RESOLVED) else FIRING
    found = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        labels = item.get("labels") if isinstance(item.get("labels"), Mapping) else {}
        notes = item.get("annotations") if isinstance(item.get("annotations"), Mapping) else {}
        alertname = _text(labels.get("alertname"))
        if not alertname:
            continue
        status = item.get("status") if item.get("status") in (FIRING, RESOLVED) else common
        found.append(
            Alert(
                status=status,
                alertname=alertname,
                service=_text(labels.get("service")),
                instance=_text(labels.get("instance")),
                severity=level(labels.get("severity")),
                fingerprint=_text(item.get("fingerprint"), 64) or _fingerprint(labels),
                summary=_text(notes.get("summary"), MAX_SUMMARY_CHARS) or None,
                starts_at=_time(item.get("startsAt")),
                ends_at=_time(item.get("endsAt")),
            )
        )
    return found


async def site_row(conn: AsyncConnection, project_id: int, code: str) -> Row:
    made = pg_insert(s).values(project_id=project_id, code=code).on_conflict_do_nothing(constraint="ops_sites_code_key")
    await conn.execute(made)
    query = select(s).where(s.c.project_id == project_id, s.c.code == code).with_for_update()
    return (await conn.execute(query)).one()


async def heartbeat(conn: AsyncConnection, site_id: int, now: datetime) -> None:
    await conn.execute(update(s).where(s.c.id == site_id).values(heartbeat_at=now, updated_at=now))


async def event(
    conn: AsyncConnection,
    incident_id: int,
    kind: str,
    actor: str,
    body: str = "",
    *,
    at: datetime,
    state: str | None = None,
    run_id: int | None = None,
) -> None:
    await conn.execute(
        insert(e).values(
            incident_id=incident_id, at=at, kind=kind, actor=actor, body=body[:8000], state=state, run_id=run_id
        )
    )


def _key(project_id: int, site: str, alert: Alert) -> tuple:
    return (
        i.c.project_id == project_id,
        i.c.site == site,
        i.c.alertname == alert.alertname,
        i.c.service == alert.service,
        i.c.instance == alert.instance,
    )


async def _active(conn: AsyncConnection, where: tuple) -> Row | None:
    query = select(i).where(*where, i.c.state != RESOLVED).order_by(i.c.id.desc()).limit(1).with_for_update()
    return (await conn.execute(query)).first()


async def _recent(conn: AsyncConnection, where: tuple, now: datetime) -> Row | None:
    query = (
        select(i)
        .where(*where, i.c.state == RESOLVED, i.c.resolved_at >= now - REOPEN_WINDOW)
        .order_by(i.c.resolved_at.desc())
        .limit(1)
        .with_for_update()
    )
    return (await conn.execute(query)).first()


async def _open(
    conn: AsyncConnection, project_id: int, site: str, alert: Alert, now: datetime, group_key: str | None
) -> Row:
    for attempt in range(5):
        number = select(func.coalesce(func.max(i.c.number), 0) + 1).where(i.c.project_id == project_id)
        made = (
            insert(i)
            .values(
                project_id=project_id,
                number=number.scalar_subquery(),
                site=site,
                alertname=alert.alertname,
                service=alert.service,
                instance=alert.instance,
                severity=alert.severity,
                state=OPEN,
                summary=alert.summary,
                group_key=group_key,
                opened_at=now,
                updated_at=now,
            )
            .returning(i)
        )
        try:
            async with conn.begin_nested():
                return (await conn.execute(made)).one()
        except IntegrityError:
            if attempt == 4:
                raise
    raise AssertionError("unreachable")


async def _upsert_alert(conn: AsyncConnection, incident_id: int, alert: Alert, now: datetime) -> str | None:
    query = select(a.c.id, a.c.status).where(a.c.incident_id == incident_id, a.c.fingerprint == alert.fingerprint)
    found = (await conn.execute(query)).first()
    values = {
        "status": alert.status,
        "severity": alert.severity,
        "starts_at": alert.starts_at,
        "ends_at": alert.ends_at,
        "summary": alert.summary,
        "updated_at": now,
    }
    if found is None:
        await conn.execute(insert(a).values(incident_id=incident_id, fingerprint=alert.fingerprint, **values))
        return None
    await conn.execute(update(a).where(a.c.id == found.id).values(**values))
    return found.status


async def firing_severity(conn: AsyncConnection, incident_id: int) -> str | None:
    query = select(a.c.severity).where(a.c.incident_id == incident_id, a.c.status == FIRING)
    found = (await conn.execute(query)).scalars().all()
    return max(found, key=lambda value: RANK.get(value, 1)) if found else None


def _shift(before: str, after: str) -> str:
    return f"{words.level(before)} → {words.level(after)}"


async def _fire(
    conn: AsyncConnection,
    project_id: int,
    site: str,
    alert: Alert,
    now: datetime,
    actor: str,
    changes: Changes,
    group_key: str | None,
) -> int:
    where = _key(project_id, site, alert)
    row = await _active(conn, where)
    change = None
    if row is None:
        row = await _recent(conn, where, now)
        if row is not None:
            reopened = {"state": OPEN, "resolved_at": None, "acknowledged_at": None, "acknowledged_by": None}
            await conn.execute(update(i).where(i.c.id == row.id).values(**reopened, updated_at=now))
            body = f"{words.HEADLINE['reopened']}: {alert.summary or alert.alertname}"
            await event(conn, row.id, "reopened", actor, body, at=now, state=OPEN)
            change = "reopened"
        else:
            row = await _open(conn, project_id, site, alert, now, group_key)
            body = f"{words.level(alert.severity)}: {alert.summary or alert.alertname}"
            await event(conn, row.id, "opened", actor, body, at=now, state=OPEN)
            change = "opened"
    changes.add(row.id, row.number, change)
    was = await _upsert_alert(conn, row.id, alert, now)
    if change is None and was != FIRING:
        body = f"Đang bật ({alert.fingerprint[:12]}): {alert.summary or alert.alertname}"
        await event(conn, row.id, "firing", actor, body, at=now)
    before = alert.severity if change == "opened" else row.severity
    severity = await firing_severity(conn, row.id) or alert.severity
    values: dict = {"updated_at": now, "severity": severity}
    if alert.summary:
        values["summary"] = alert.summary
    if group_key:
        values["group_key"] = group_key
    if change is None and RANK[severity] > RANK[before]:
        await event(conn, row.id, "escalated", actor, _shift(before, severity), at=now, state=OPEN)
        changes.add(row.id, row.number, "escalated")
        if row.state in (ACKNOWLEDGED, MITIGATED):
            values["state"] = OPEN
    elif change is None and RANK[severity] < RANK[before]:
        await event(conn, row.id, "firing", actor, _shift(before, severity), at=now)
    await conn.execute(update(i).where(i.c.id == row.id).values(**values))
    return row.id


async def _settle(conn: AsyncConnection, project_id: int, site: str, alert: Alert, now: datetime) -> None:
    firing = (
        select(a.c.id)
        .join(i, i.c.id == a.c.incident_id)
        .where(*_key(project_id, site, alert), a.c.fingerprint == alert.fingerprint, a.c.status == FIRING)
    )
    values = {"status": RESOLVED, "ends_at": alert.ends_at, "updated_at": now}
    await conn.execute(update(a).where(a.c.id.in_(firing.scalar_subquery())).values(**values))


async def _clear(conn: AsyncConnection, project_id: int, site: str, alert: Alert, now: datetime, actor: str, changes):
    row = await _active(conn, _key(project_id, site, alert))
    if row is None:
        await _settle(conn, project_id, site, alert, now)
        return None
    await _upsert_alert(conn, row.id, alert, now)
    left = await firing_severity(conn, row.id)
    changes.add(row.id, row.number)
    if left is None:
        resolved = {"state": RESOLVED, "resolved_at": now, "updated_at": now}
        await conn.execute(update(i).where(i.c.id == row.id).values(**resolved))
        await event(conn, row.id, "resolved", actor, "Mọi cảnh báo của sự cố đã hết", at=now, state=RESOLVED)
        changes.add(row.id, row.number, "resolved")
    elif left != row.severity:
        await conn.execute(update(i).where(i.c.id == row.id).values(severity=left, updated_at=now))
        await event(conn, row.id, "firing", actor, _shift(row.severity, left), at=now)
    return row.id


async def apply(
    conn: AsyncConnection,
    project_id: int,
    site: str,
    alert: Alert,
    *,
    now: datetime,
    actor: str,
    changes: Changes,
    group_key: str | None = None,
) -> int | None:
    if alert.status == FIRING:
        return await _fire(conn, project_id, site, alert, now, actor, changes, group_key)
    return await _clear(conn, project_id, site, alert, now, actor, changes)


async def incident(conn: AsyncConnection, project_id: int, number: int, *, lock: bool = False) -> Row | None:
    query = select(i).where(i.c.project_id == project_id, i.c.number == number)
    return (await conn.execute(query.with_for_update() if lock else query)).first()


async def by_id(conn: AsyncConnection, incident_id: int, *, lock: bool = False) -> Row:
    query = select(i).where(i.c.id == incident_id)
    return (await conn.execute(query.with_for_update() if lock else query)).one()


__all__ = [
    "Alert",
    "Changes",
    "Touched",
    "WATCHDOG",
    "apply",
    "by_id",
    "event",
    "firing_severity",
    "heartbeat",
    "incident",
    "level",
    "number_of",
    "read_alerts",
    "ref",
    "site_row",
]
