"""The routes of ops under /v1/x/ops/<project>/ for a member with a grant on a project that enabled it: a reader reads
incidents and sites, a writer acknowledges, notes and resolves, an admin reads a site's token."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Path, Query, Request
from fastapi.responses import JSONResponse

from evo_agents.hub.server import core_plugin_api as hub
from evo_core_plugins.ops import cli_text, service
from evo_core_plugins.ops.models import (
    OpsAckIn,
    OpsIncident,
    OpsIncidentSummary,
    OpsNoteIn,
    OpsSite,
    OpsSiteToken,
    State,
)
from evo_core_plugins.ops.settings import SITE_CODE

REFUSALS = {code: {"model": hub.ErrorBody} for code in (403, 404, 409, 422)}
ProjectName = Annotated[str, Path(pattern=hub.PROJECT_NAME)]
Ref = Annotated[str, Path(pattern=r"^[Oo][Pp][Ss]-[0-9]{1,9}$", description="the incident, OPS-<n>")]
SiteName = Annotated[str, Path(pattern=SITE_CODE.pattern, description="the site's code")]
Render = Annotated[
    Literal["text"] | None,
    Query(description="text: the words `evo-agents hub ops` prints, as {text}, instead of the answer"),
]

router = APIRouter(tags=["plugins"], responses={401: {"model": hub.ErrorBody}, **REFUSALS})


def _words(found, render: str | None, word):
    if render != "text":
        return found
    data = (
        [item.model_dump(mode="json") for item in found] if isinstance(found, list) else found.model_dump(mode="json")
    )
    return JSONResponse({"text": word(data)})


async def _answer(request: Request, user: hub.Session, project: str, work, *, role: str = "reader"):
    async with hub.begin(request) as conn:
        who = await service.viewer(conn, user, project, hub.hub_config(request), role=role)
        return await work(conn, who, datetime.now(UTC))


@router.get("/{project}/incidents", response_model=list[OpsIncidentSummary])
async def list_incidents(
    request: Request,
    project: ProjectName,
    user: hub.Caller,
    site: Annotated[str | None, Query(pattern=SITE_CODE.pattern, description="one site's incidents")] = None,
    state: Annotated[State | None, Query(description="only incidents in this state")] = None,
    every: Annotated[bool, Query(alias="all", description="resolved incidents too")] = False,
    render: Render = None,
):
    """The project's incidents, newest first: those not resolved, or every one with all=true."""

    async def work(conn, who, now):
        return await service.list_incidents(conn, who, site=site, state=state, every=every)

    return _words(await _answer(request, user, project, work), render, cli_text.incidents)


@router.get("/{project}/incidents/{ref}", response_model=OpsIncident)
async def show_incident(request: Request, project: ProjectName, ref: Ref, user: hub.Caller, render: Render = None):
    """One incident with its alerts and its timeline."""

    async def work(conn, who, now):
        return await service.show(conn, who, ref)

    return _words(await _answer(request, user, project, work), render, cli_text.incident)


@router.post("/{project}/incidents/{ref}/ack", response_model=OpsIncident)
async def ack_incident(
    request: Request,
    project: ProjectName,
    ref: Ref,
    user: hub.Caller,
    body: OpsAckIn | None = None,
    render: Render = None,
):
    """Acknowledge an open incident, which stops its reminders (writer)."""

    async def work(conn, who, now):
        return await service.ack(conn, who, ref, body.body if body else None, now)

    return _words(await _answer(request, user, project, work, role="writer"), render, cli_text.incident)


@router.post("/{project}/incidents/{ref}/notes", response_model=OpsIncident)
async def note_incident(
    request: Request, project: ProjectName, ref: Ref, body: OpsNoteIn, user: hub.Caller, render: Render = None
):
    """Add a note to the timeline, and move the incident to acknowledged, mitigated or resolved (writer)."""

    async def work(conn, who, now):
        return await service.note(conn, who, ref, body, now)

    return _words(await _answer(request, user, project, work, role="writer"), render, cli_text.incident)


@router.post("/{project}/incidents/{ref}/resolve", response_model=OpsIncident)
async def resolve_incident(
    request: Request,
    project: ProjectName,
    ref: Ref,
    user: hub.Caller,
    body: OpsAckIn | None = None,
    render: Render = None,
):
    """Resolve the incident by hand, with what was done (writer); the same key firing within 30 minutes reopens it."""

    async def work(conn, who, now):
        return await service.resolve(conn, who, ref, body.body if body else None, now)

    return _words(await _answer(request, user, project, work, role="writer"), render, cli_text.incident)


@router.get("/{project}/sites", response_model=list[OpsSite])
async def list_sites(request: Request, project: ProjectName, user: hub.Caller, render: Render = None):
    """Each site of the config: the age of its last Watchdog, its probes and its incidents not resolved."""

    async def work(conn, who, now):
        return await service.sites(conn, who, now)

    return _words(await _answer(request, user, project, work), render, cli_text.sites)


@router.get("/{project}/sites/{site}/token", response_model=OpsSiteToken)
async def site_token(request: Request, project: ProjectName, site: SiteName, user: hub.Caller, render: Render = None):
    """The bearer token the site's Alertmanager sends, derived from webhook_secret, and the webhook's URL (admin)."""

    async def work(conn, who, now):
        return await service.site_token(conn, who, site)

    return _words(await _answer(request, user, project, work, role="admin"), render, cli_text.token)


__all__ = ["router"]
