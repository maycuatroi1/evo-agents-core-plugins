"""The public webhook a site's Alertmanager posts to, ``POST /v1/hooks/ops/{project}/alertmanager/{site}`` (seam
ops-alert-webhook): a bearer token per site, alerts in, incidents out."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import time
from collections import deque
from datetime import UTC, datetime

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import JSONResponse

from evo_agents.hub.server import core_plugin_api as hub
from evo_core_plugins.ops import alerting, incidents, settings, watch

log = logging.getLogger(__name__)

PATH = "/v1/hooks/ops/{project}/alertmanager/{site}"
MAX_BODY_BYTES = 1024 * 1024
PER_MINUTE = 120
NOT_FOUND = "Not Found"
MAX_PROJECT_CHARS = 100

router = APIRouter(include_in_schema=False)


def site_token(secret: str, project: str, site: str) -> str:
    return hmac.new(secret.encode(), f"{project}:{site}".encode(), hashlib.sha256).hexdigest()


class Limiter:
    def __init__(self, per_minute: int = PER_MINUTE):
        self.per_minute = per_minute
        self.seen: dict[tuple[str, str], deque] = {}

    def take(self, key: tuple[str, str], now: float | None = None) -> bool:
        moment = time.monotonic() if now is None else now
        times = self.seen.setdefault(key, deque())
        while times and moment - times[0] >= 60:
            times.popleft()
        if len(times) >= self.per_minute:
            return False
        times.append(moment)
        return True


LIMITER = Limiter()


def _bearer(request: Request) -> str:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


async def _config(request: Request, project: str) -> settings.Config | None:
    if len(project) > MAX_PROJECT_CHARS:
        return None
    try:
        async with hub.begin(request) as conn:
            return await settings.config(conn, project, hub.hub_config(request))
    except hub.Refused:
        return None


async def _body(request: Request) -> bytes:
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise HTTPException(413, f"an Alertmanager notification is at most {MAX_BODY_BYTES} bytes")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            raise HTTPException(413, f"an Alertmanager notification is at most {MAX_BODY_BYTES} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


async def intake(conn, project: str, config: settings.Config, site: str, payload: dict, now: datetime):
    project_id = (await hub.read_project(conn, settings.handle(), project)).id
    row = await incidents.site_row(conn, project_id, site)
    alerts = incidents.read_alerts(payload)
    group_key = payload.get("groupKey") if isinstance(payload.get("groupKey"), str) else None
    changes = incidents.Changes()
    beat = False
    for alert in alerts:
        if alert.alertname == incidents.WATCHDOG:
            beat = True
            continue
        await incidents.apply(
            conn, project_id, site, alert, now=now, actor="alertmanager", changes=changes, group_key=group_key
        )
    if beat:
        await incidents.heartbeat(conn, row.id, now)
        back = watch.silent(incidents.RESOLVED, "")
        await incidents.apply(conn, project_id, site, back, now=now, actor="hub", changes=changes)
    await alerting.announce(conn, project, config, changes, now)
    return project_id, len(alerts), changes


@router.post(PATH, status_code=202)
async def alertmanager(request: Request, project: str, site: str, background: BackgroundTasks) -> JSONResponse:
    given = _bearer(request)
    config = await _config(request, project)
    secret = config.secret if config is not None and config.secret else secrets.token_hex(32)
    expected = site_token(secret, project, site)
    matches = hmac.compare_digest(given.encode(), expected.encode())
    if config is None or not config.secret or site not in config.sites or not given or not matches:
        raise HTTPException(404, NOT_FOUND)
    if not LIMITER.take((project, site)):
        raise HTTPException(429, f"a site posts at most {LIMITER.per_minute} notifications a minute")
    raw = await _body(request)
    try:
        payload = json.loads(raw)
    except ValueError:
        raise HTTPException(422, "an Alertmanager notification is a JSON object") from None
    if not isinstance(payload, dict):
        raise HTTPException(422, "an Alertmanager notification is a JSON object")
    now = datetime.now(UTC)
    async with hub.begin(request) as conn:
        project_id, accepted, changes = await intake(conn, project, config, site, payload, now)
    touched = [found.id for found in changes]
    if touched:
        background.add_task(_mail, request, project, project_id, config, touched)
    log.info("ops alerts in", extra={"project": project, "site": site, "accepted": accepted})
    return JSONResponse({"accepted": accepted, "incidents": changes.refs}, status_code=202)


async def _mail(request: Request, project: str, project_id: int, config: settings.Config, touched: list[int]) -> None:
    try:
        async with hub.begin(request) as conn:
            ids = await alerting.due_ids(conn, project_id, touched)
        await alerting.deliver(
            lambda: hub.begin(request), project, config, hub.hub_config(request), ids, now=datetime.now(UTC)
        )
    except Exception:  # the next tick of the job sends what is left; the webhook has answered already
        log.exception("ops mail after the webhook failed", extra={"project": project})


__all__ = ["LIMITER", "Limiter", "MAX_BODY_BYTES", "PATH", "PER_MINUTE", "router", "site_token"]
