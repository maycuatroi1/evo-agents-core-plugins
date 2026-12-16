"""What the routes and the tools of ops do for a member: read incidents and sites, acknowledge, note, resolve, and
give an admin a site's token."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.engine import Row
from sqlalchemy.ext.asyncio import AsyncConnection

from evo_agents.hub.server import core_plugin_api as hub
from evo_core_plugins.ops import alerting, hooks, incidents, notices, settings, tables
from evo_core_plugins.ops.models import (
    OpsAlert,
    OpsEvent,
    OpsIncident,
    OpsIncidentSummary,
    OpsNoteIn,
    OpsProbe,
    OpsSite,
    OpsSiteToken,
)

i, a, e, s = tables.incidents, tables.alerts, tables.events, tables.sites
LIST_LIMIT = 500


@dataclass(frozen=True)
class Viewer:
    session: hub.Session
    access: hub.ProjectRef
    actor: str
    config: settings.Config
    hub_config: object

    @property
    def project(self) -> str:
        return self.access.name


async def viewer(
    conn: AsyncConnection,
    session: hub.Session,
    project: str,
    hub_config,
    *,
    role: str = "reader",
    actor: str | None = None,
) -> Viewer:
    access = await hub.project_access(conn, session, project, role=role)
    config = await settings.config(conn, project, hub_config)
    return Viewer(session, access, actor or session.login, config, hub_config)


def summary(row: Row) -> OpsIncidentSummary:
    return OpsIncidentSummary(
        ref=incidents.ref(row.number),
        site=row.site,
        alertname=row.alertname,
        service=row.service,
        instance=row.instance,
        severity=row.severity,
        state=row.state,
        summary=row.summary,
        opened_at=row.opened_at,
        updated_at=row.updated_at,
        resolved_at=row.resolved_at,
        acknowledged_at=row.acknowledged_at,
        acknowledged_by=row.acknowledged_by,
        agent_runs=list(row.agent_runs or []),
    )


async def list_incidents(
    conn: AsyncConnection, who: Viewer, *, site: str | None = None, state: str | None = None, every: bool = False
) -> list[OpsIncidentSummary]:
    query = select(i).where(i.c.project_id == who.access.id)
    if site:
        query = query.where(i.c.site == site)
    if state:
        query = query.where(i.c.state == state)
    elif not every:
        query = query.where(i.c.state != incidents.RESOLVED)
    rows = (await conn.execute(query.order_by(i.c.number.desc()).limit(LIST_LIMIT))).all()
    return [summary(row) for row in rows]


async def _row(conn: AsyncConnection, who: Viewer, ref: str, *, lock: bool = False) -> Row:
    number = incidents.number_of(ref)
    row = None if number is None else await incidents.incident(conn, who.access.id, number, lock=lock)
    if row is None:
        raise hub.Refused(404, f"project {who.project} has no incident {ref}")
    return row


async def detail(conn: AsyncConnection, who: Viewer, row: Row) -> OpsIncident:
    alerts = (await conn.execute(select(a).where(a.c.incident_id == row.id).order_by(a.c.id))).all()
    events = (await conn.execute(select(e).where(e.c.incident_id == row.id).order_by(e.c.id))).all()
    ref = incidents.ref(row.number)
    return OpsIncident(
        **summary(row).model_dump(),
        alerts=[
            OpsAlert(
                fingerprint=found.fingerprint,
                status=found.status,
                severity=found.severity,
                summary=found.summary,
                starts_at=found.starts_at,
                ends_at=found.ends_at,
            )
            for found in alerts
        ],
        timeline=[
            OpsEvent(
                id=found.id,
                at=found.at,
                kind=found.kind,
                actor=found.actor,
                body=found.body,
                state=found.state,
                run_id=found.run_id,
            )
            for found in events
        ],
        link=notices.page_link(who.project, ref),
    )


async def show(conn: AsyncConnection, who: Viewer, ref: str) -> OpsIncident:
    return await detail(conn, who, await _row(conn, who, ref))


async def _move(conn: AsyncConnection, who: Viewer, row: Row, state: str, now: datetime) -> dict:
    values: dict = {"state": state, "updated_at": now}
    if state == incidents.ACKNOWLEDGED:
        values |= {"acknowledged_at": now, "acknowledged_by": who.actor}
    if state == incidents.RESOLVED:
        values["resolved_at"] = now
    await conn.execute(update(i).where(i.c.id == row.id).values(**values))
    return values


def _allowed(row: Row, state: str) -> bool:
    if row.state == state:
        return False
    if row.state == incidents.RESOLVED:
        raise hub.Refused(409, f"{incidents.ref(row.number)} is resolved: a note is all it takes now")
    if state == incidents.ACKNOWLEDGED:
        return row.state == incidents.OPEN
    return True


async def _resolved(conn: AsyncConnection, who: Viewer, row: Row, now: datetime) -> None:
    changes = incidents.Changes()
    changes.add(row.id, row.number, "resolved")
    await alerting.announce(conn, who.project, who.config, changes, now)


async def ack(conn: AsyncConnection, who: Viewer, ref: str, body: str | None, now: datetime) -> OpsIncident:
    row = await _row(conn, who, ref, lock=True)
    if _allowed(row, incidents.ACKNOWLEDGED):
        await _move(conn, who, row, incidents.ACKNOWLEDGED, now)
        text = body or f"{who.actor} đã nhận sự cố"
        await incidents.event(conn, row.id, "ack", who.actor, text, at=now, state=incidents.ACKNOWLEDGED)
    elif body:
        await incidents.event(conn, row.id, "note", who.actor, body, at=now)
    return await detail(conn, who, await incidents.by_id(conn, row.id))


async def note(conn: AsyncConnection, who: Viewer, ref: str, body: OpsNoteIn, now: datetime) -> OpsIncident:
    row = await _row(conn, who, ref, lock=True)
    moved = body.state is not None and _allowed(row, body.state)
    if moved:
        await _move(conn, who, row, body.state, now)
    kind = "ack" if moved and body.state == incidents.ACKNOWLEDGED else "note"
    await incidents.event(conn, row.id, kind, who.actor, body.body, at=now, state=body.state if moved else None)
    if moved and body.state == incidents.RESOLVED:
        await _resolved(conn, who, row, now)
    if body.needs_human:
        await notices.needs_human(conn, who.project, await incidents.by_id(conn, row.id), body.body, now)
    return await detail(conn, who, await incidents.by_id(conn, row.id))


async def resolve(conn: AsyncConnection, who: Viewer, ref: str, body: str | None, now: datetime) -> OpsIncident:
    given = OpsNoteIn(body=body or f"{who.actor} đóng sự cố", state=incidents.RESOLVED)
    return await note(conn, who, ref, given, now)


def _probe(probe: settings.Probe, state: dict) -> OpsProbe:
    checked = state.get("checked_at")
    return OpsProbe(
        url=probe.url,
        expected=probe.status,
        ok=state.get("ok"),
        failures=int(state.get("failures") or 0),
        status=state.get("status"),
        error=state.get("error"),
        checked_at=datetime.fromisoformat(checked) if isinstance(checked, str) else None,
    )


async def sites(conn: AsyncConnection, who: Viewer, now: datetime) -> list[OpsSite]:
    rows = {row.code: row for row in (await conn.execute(select(s).where(s.c.project_id == who.access.id))).all()}
    query = (
        select(i.c.site, i.c.number)
        .where(i.c.project_id == who.access.id, i.c.state != incidents.RESOLVED)
        .order_by(i.c.number)
    )
    open_by_site: dict[str, list[str]] = {}
    for site, number in (await conn.execute(query)).all():
        open_by_site.setdefault(site, []).append(incidents.ref(number))
    found = []
    for site in who.config.sites.values():
        row = rows.get(site.code)
        beat = row.heartbeat_at if row is not None else None
        age = int((now - beat).total_seconds()) if beat is not None else None
        states = (row.probes or {}) if row is not None else {}
        found.append(
            OpsSite(
                code=site.code,
                title=site.title,
                heartbeat_at=beat,
                heartbeat_age_seconds=age,
                heartbeat_minutes=site.heartbeat_minutes,
                silent=age is not None and age > site.heartbeat_minutes * 60,
                probes=[_probe(probe, states.get(probe.url) or {}) for probe in site.probes],
                open_incidents=open_by_site.get(site.code, []),
            )
        )
    return found


async def site_token(conn: AsyncConnection, who: Viewer, site: str) -> OpsSiteToken:
    if site not in who.config.sites:
        raise hub.Refused(404, f"site {site} is not in the config of plugin ops in project {who.project}")
    if not who.config.secret:
        raise hub.Refused(409, f"plugin ops has no webhook_secret in project {who.project}: an admin sets it first")
    token = hooks.site_token(who.config.secret, who.project, site)
    path = hooks.PATH.format(project=who.project, site=site)
    await hub.audit(conn, settings.handle(), who.session, "ops.site_token", f"site:{site}", project=who.access)
    return OpsSiteToken(site=site, token=token, url=hub.web_url(who.hub_config, path))


__all__ = ["Viewer", "ack", "detail", "list_incidents", "note", "resolve", "show", "site_token", "sites", "viewer"]
