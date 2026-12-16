"""The job ``watch``, every minute: a site whose Watchdog went silent, a URL of a site failing twice in a row, critical
incidents nobody acknowledged, and the mail left due."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import update

from evo_agents.hub.server import core_plugin_api as hub
from evo_core_plugins.ops import alerting, incidents, settings, tables, words

log = logging.getLogger(__name__)

JOB = "watch"
CRON = "* * * * *"
SILENT, PROBE_FAILED = "OpsSiteSilent", "OpsProbeFailed"
MONITORING = "monitoring"
FAILURES_TO_OPEN = 2
PROBE_CONCURRENCY = 16
MAIL_BUDGET_SECONDS = 90
USER_AGENT = "evo-agents-ops-probe/1"
TRANSPORT: httpx.AsyncBaseTransport | None = None


@dataclass(frozen=True)
class Outcome:
    ok: bool
    status: int | None = None
    error: str | None = None

    @property
    def said(self) -> str:
        return f"HTTP {self.status}" if self.status is not None else (self.error or "no answer")


def silent(status: str, summary: str) -> incidents.Alert:
    return incidents.Alert(status, SILENT, MONITORING, "", "critical", "ops:silent", summary or None)


def probe_failed(url: str, status: str, summary: str) -> incidents.Alert:
    fingerprint = "ops:probe:" + hashlib.sha256(url.encode()).hexdigest()[:16]
    return incidents.Alert(status, PROBE_FAILED, MONITORING, url, "critical", fingerprint, summary or None)


async def check(client: httpx.AsyncClient, probe: settings.Probe) -> Outcome:
    try:
        answer = await asyncio.wait_for(client.get(probe.url, timeout=probe.timeout), probe.timeout + 2)
    except (httpx.HTTPError, TimeoutError) as exc:
        return Outcome(False, None, type(exc).__name__)
    return Outcome(answer.status_code == probe.status, answer.status_code)


async def probe_all(work: Iterable[tuple[str, settings.Config]]) -> dict[tuple[str, str, str], Outcome]:
    wanted = [
        ((project, site.code, probe.url), probe)
        for project, config in work
        for site in config.sites.values()
        for probe in site.probes
    ]
    if not wanted:
        return {}
    gate = asyncio.Semaphore(PROBE_CONCURRENCY)
    headers = {"user-agent": USER_AGENT}
    async with httpx.AsyncClient(transport=TRANSPORT, follow_redirects=False, headers=headers) as client:

        async def one(key, probe):
            async with gate:
                return key, await check(client, probe)

        return dict(await asyncio.gather(*(one(key, probe) for key, probe in wanted)))


def _changed(changes: incidents.Changes, incident_id: int | None, *wanted: str) -> bool:
    found = changes.by_id.get(incident_id) if incident_id is not None else None
    return found is not None and any(change in found.changes for change in wanted)


async def _site(conn, project_id: int, site: settings.Site, outcomes: dict, project: str, now, changes) -> None:
    row = await incidents.site_row(conn, project_id, site.code)
    if row.heartbeat_at is not None:
        late = now - row.heartbeat_at > timedelta(minutes=site.heartbeat_minutes)
        said = f"Không nhận được Watchdog của {site.code} từ {words.moment(row.heartbeat_at)}"
        alert = silent(incidents.FIRING, said) if late else silent(incidents.RESOLVED, "")
        await incidents.apply(conn, project_id, site.code, alert, now=now, actor="hub", changes=changes)
    kept = {}
    for probe in site.probes:
        before = (row.probes or {}).get(probe.url) or {}
        outcome = outcomes.get((project, site.code, probe.url))
        if outcome is None:
            kept[probe.url] = before
            continue
        failures = 0 if outcome.ok else int(before.get("failures") or 0) + 1
        kept[probe.url] = {
            "ok": outcome.ok,
            "failures": failures,
            "status": outcome.status,
            "error": outcome.error,
            "expected": probe.status,
            "checked_at": now.isoformat(),
        }
        if outcome.ok:
            alert = probe_failed(probe.url, incidents.RESOLVED, "")
            found = await incidents.apply(conn, project_id, site.code, alert, now=now, actor="hub", changes=changes)
            if _changed(changes, found, "resolved"):
                await incidents.event(conn, found, "probe", "hub", f"{probe.url}: trở lại {outcome.said}", at=now)
        elif failures >= FAILURES_TO_OPEN:
            said = f"{probe.url}: {outcome.said}, mong đợi HTTP {probe.status}"
            alert = probe_failed(probe.url, incidents.FIRING, said)
            found = await incidents.apply(conn, project_id, site.code, alert, now=now, actor="hub", changes=changes)
            if _changed(changes, found, "opened", "reopened"):
                await incidents.event(conn, found, "probe", "hub", f"{said}, {failures} lần liền", at=now)
    await conn.execute(update(tables.sites).where(tables.sites.c.id == row.id).values(probes=kept, updated_at=now))


async def tick(
    begin: alerting.Begin,
    hub_config,
    project: str,
    config: settings.Config,
    outcomes: dict,
    *,
    now: datetime,
    deadline: float | None = None,
) -> dict:
    changes = incidents.Changes()
    async with begin() as conn:
        project_id = (await hub.read_project(conn, settings.handle(), project)).id
        for site in config.sites.values():
            await _site(conn, project_id, site, outcomes, project, now, changes)
        await alerting.announce(conn, project, config, changes, now)
        reminded = await alerting.remind(conn, project, project_id, now)
    async with begin() as conn:
        ids = await alerting.due_ids(conn, project_id)
    mailed = await alerting.deliver(begin, project, config, hub_config, ids, now=now, deadline=deadline)
    return {"changed": [t.ref for t in changes if t.changes], "reminded": reminded, **mailed}


async def sweep(context: hub.Context, projects: Iterable[str], *, now: datetime) -> dict:
    started = time.monotonic()
    wanted = set(projects)
    async with hub.transaction(context) as conn:
        found = await hub.project_configs(conn, settings.handle(), context.config)
    work = [(item.project, settings.parse(item.values)) for item in found if item.project in wanted]
    outcomes = await probe_all(work)
    done = {}
    for project, config in work:
        try:
            done[project] = await tick(
                lambda: hub.transaction(context),
                context.config,
                project,
                config,
                outcomes,
                now=now,
                deadline=started + MAIL_BUDGET_SECONDS,
            )
        except Exception:  # one project's failure leaves the others their watch
            log.exception("ops watch failed", extra={"project": project})
            done[project] = {"failed": True}
    return {"projects": done}


async def run(params: dict, context: hub.Context) -> dict:
    return await sweep(context, params.get("projects") or [], now=datetime.now(UTC))


__all__ = [
    "CRON",
    "JOB",
    "PROBE_FAILED",
    "SILENT",
    "TRANSPORT",
    "Outcome",
    "probe_all",
    "run",
    "silent",
    "sweep",
    "tick",
]
