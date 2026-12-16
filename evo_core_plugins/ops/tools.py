"""The MCP tools of ops: ``ops__incidents``, ``ops__incident``, ``ops__note`` and ``ops__resolve``. A call acts for
the member ``hub.tool_caller`` names, else for the member who dispatched the run, as ``agent`` when the run is the
project's on-call agent's."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncConnection

from evo_agents.hub.server import core_plugin_api as hub
from evo_core_plugins.ops import agent, service, settings
from evo_core_plugins.ops.models import OpsNoteIn

_REF = {"type": "string", "description": "the incident, OPS-<n>"}

INCIDENTS_SCHEMA = {
    "type": "object",
    "properties": {
        "site": {"type": "string", "description": "one site's incidents"},
        "state": {"type": "string", "enum": ["open", "acknowledged", "mitigated", "resolved"]},
        "all": {"type": "boolean", "description": "resolved incidents too"},
    },
}
INCIDENT_SCHEMA = {"type": "object", "properties": {"ref": _REF}, "required": ["ref"]}
NOTE_SCHEMA = {
    "type": "object",
    "properties": {
        "ref": _REF,
        "body": {"type": "string", "description": "every command you ran and what you found, or what was done"},
        "state": {"type": "string", "enum": ["acknowledged", "mitigated", "resolved"]},
        "needs_human": {"type": "boolean", "description": "tell the project's admins a person is needed"},
    },
    "required": ["ref", "body"],
}
RESOLVE_SCHEMA = {
    "type": "object",
    "properties": {"ref": _REF, "body": {"type": "string", "description": "what resolved it"}},
    "required": ["ref"],
}


def _text(text: str, *, error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": text}], "is_error": error}


def _json(found) -> dict:
    data = (
        [item.model_dump(mode="json") for item in found] if isinstance(found, list) else found.model_dump(mode="json")
    )
    return _text(json.dumps(data, ensure_ascii=False))


async def _is_oncall(conn: AsyncConnection, project: str, run_id: int) -> bool:
    run = await hub.read_run(conn, settings.handle(), run_id)
    kind = await hub.enabled_agent_type(conn, settings.handle(), project, agent.ONCALL)
    return run is not None and kind is not None and run.project == project and run.profile_id == kind.profile_id


async def _viewer(conn: AsyncConnection, context: hub.Context, params: dict, role: str) -> service.Viewer:
    if context.project is None:
        raise hub.Refused(404, "the tool is called in a project")
    caller = await hub.tool_caller(conn, settings.handle(), context, params)
    session, actor = caller.session, None
    if session is None and caller.run_id is not None:
        session = await hub.run_member(conn, settings.handle(), context.project, caller.run_id)
        if session is not None and await _is_oncall(conn, context.project, caller.run_id):
            actor = "agent"
    if session is None:
        raise hub.Refused(403, f"nobody with a grant on project {context.project} makes this call")
    return await service.viewer(conn, session, context.project, context.config, role=role, actor=actor)


async def _call(params: dict, context: hub.Context, work, *, role: str = "reader") -> dict:
    arguments = params.get("arguments") or {}
    try:
        async with hub.transaction(context) as conn:
            who = await _viewer(conn, context, params, role)
            return _json(await work(conn, who, arguments, datetime.now(UTC)))
    except hub.Refused as exc:
        return _text(f"refused: {exc.detail}", error=True)
    except ValidationError as exc:
        said = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()[:5])
        return _text(f"refused: {said}", error=True)


def _ref(arguments: dict) -> str:
    ref = arguments.get("ref")
    if not isinstance(ref, str) or not ref.strip():
        raise hub.Refused(422, "ref names the incident, OPS-<n>")
    return ref.strip()


async def list_incidents(params: dict, context: hub.Context) -> dict:
    async def work(conn, who, arguments, now):
        return await service.list_incidents(
            conn,
            who,
            site=arguments.get("site") or None,
            state=arguments.get("state") or None,
            every=bool(arguments.get("all")),
        )

    return await _call(params, context, work)


async def show_incident(params: dict, context: hub.Context) -> dict:
    async def work(conn, who, arguments, now):
        return await service.show(conn, who, _ref(arguments))

    return await _call(params, context, work)


async def note(params: dict, context: hub.Context) -> dict:
    async def work(conn, who, arguments, now):
        given = {key: arguments[key] for key in ("body", "state", "needs_human") if arguments.get(key) is not None}
        return await service.note(conn, who, _ref(arguments), OpsNoteIn.model_validate(given), now)

    return await _call(params, context, work, role="writer")


async def resolve(params: dict, context: hub.Context) -> dict:
    async def work(conn, who, arguments, now):
        return await service.resolve(conn, who, _ref(arguments), arguments.get("body") or None, now)

    return await _call(params, context, work, role="writer")


__all__ = [
    "INCIDENTS_SCHEMA",
    "INCIDENT_SCHEMA",
    "NOTE_SCHEMA",
    "RESOLVE_SCHEMA",
    "list_incidents",
    "note",
    "resolve",
    "show_incident",
]
