"""The core plugin ops: the alerts of a site's Alertmanager as incidents with a timeline, notices, mail and an on-call
agent (``docs/ops-plugin.md``). The package imports no other core plugin (import-linter contract
``plugins-own-package``)."""

import json
from pathlib import Path

SERVER = "evo_core_plugins.ops.server"
HOOKS = "evo_core_plugins.ops.hooks"
TOOLS = "evo_core_plugins.ops.tools"
AGENT = "evo_core_plugins.ops.agent"
WATCH = "evo_core_plugins.ops.watch"

TABLES = (
    ("ops_sites", "Each site of a project: when its last Watchdog arrived and how its probes fared"),
    ("ops_incidents", "The incidents of a project, OPS-<n>, by site, alert, service and instance"),
    ("ops_alerts", "The alerts of an incident, by fingerprint, with their status and level"),
    ("ops_incident_events", "The timeline of an incident: what changed, who did it and what was said"),
)

PAGES = {
    "incidents": {
        "title": "Ops",
        "icon": "shield-check",
        "description": "The incidents of the project's sites, their timeline, and the sites' heartbeats",
        "entry": "pages/incidents.html",
        "area": "development",
    },
}

CLI = json.loads(Path(__file__).with_name("cli.json").read_text(encoding="utf-8"))


def _tools() -> list[dict]:
    from evo_core_plugins.ops import tools

    return [
        {
            "name": "incidents",
            "title": "List incidents",
            "description": "The project's incidents not resolved, newest first, of one site or in one state; with all "
            "true the resolved ones too.",
            "python": f"{TOOLS}:list_incidents",
            "input_schema": tools.INCIDENTS_SCHEMA,
        },
        {
            "name": "incident",
            "title": "Read an incident",
            "description": "One incident by its ref, OPS-<n>: its site, alert, level, state, alerts and timeline.",
            "python": f"{TOOLS}:show_incident",
            "input_schema": tools.INCIDENT_SCHEMA,
        },
        {
            "name": "note",
            "title": "Note on an incident",
            "description": "Add a note to an incident's timeline: each command run and what it showed. state moves it "
            "to acknowledged, mitigated or resolved; needs_human tells the project's admins (writer).",
            "python": f"{TOOLS}:note",
            "input_schema": tools.NOTE_SCHEMA,
        },
        {
            "name": "resolve",
            "title": "Resolve an incident",
            "description": "Resolve an incident with what resolved it (writer). The same alert firing again within 30 "
            "minutes reopens it.",
            "python": f"{TOOLS}:resolve",
            "input_schema": tools.RESOLVE_SCHEMA,
        },
    ]


def _manifest() -> dict:
    from evo_core_plugins.ops.agent import INSTRUCTIONS, ONCALL
    from evo_core_plugins.ops.notices import NOTICE_KINDS
    from evo_core_plugins.ops.settings import CONFIG
    from evo_core_plugins.ops.watch import CRON, JOB

    return {
        "id": "ops",
        "version": "1.0.1",
        "publisher": "evo-agents",
        "tier": "core",
        "name": "Ops",
        "description": "Alerts of a site's Alertmanager as incidents with a timeline, notices, mail and an on-call "
        "agent.",
        "engines": {"evo-agents": ">=0.21"},
        "plugin_api": 1,
        "permissions": [],
        "config": CONFIG,
        "schema": {
            "metadata": "evo_core_plugins.ops.tables:metadata",
            "migrations": "evo_core_plugins.ops.migrations",
        },
        "ui": "evo_core_plugins.ops:ui",
        "contributes": {
            "routes": [
                {"name": "ops", "title": "The incidents and sites of a project", "python": f"{SERVER}:router"},
                {
                    "name": "hooks",
                    "title": "The webhook of a site's Alertmanager",
                    "python": f"{HOOKS}:router",
                    "prefix": "",
                },
            ],
            "pages": [{"name": name, **page} for name, page in PAGES.items()],
            "notice_kinds": [
                {"name": name, "title": title, "default_tier": tier} for name, title, tier in NOTICE_KINDS
            ],
            "jobs": [
                {
                    "name": JOB,
                    "title": "Heartbeats, probes, reminders and mail",
                    "description": "Every minute: a site whose Watchdog went silent, a URL of a site failing twice in "
                    "a row, critical incidents nobody acknowledged, and the mail left due.",
                    "python": f"{WATCH}:run",
                    "cron": CRON,
                }
            ],
            "events": [
                {
                    "name": "results",
                    "title": "An on-call run ended",
                    "description": "The run goes on the incident's timeline; a failed one tells the admins.",
                    "python": f"{AGENT}:on_task_result",
                    "on": ["task.result"],
                }
            ],
            "agent_types": [
                {
                    "name": ONCALL,
                    "title": "On-call",
                    "description": "Diagnoses one incident of a production site and does only the safe actions of "
                    "the project's runbook; asks a person for the rest.",
                    "mentioned_by": "admin",
                    "events": ["results"],
                    "pages": ["incidents"],
                    "profile": {
                        "handle": ONCALL,
                        "name": "On-call",
                        "description": "Handles one incident of a production site by the project's runbook.",
                        "instructions": INSTRUCTIONS,
                    },
                }
            ],
            "mcp_tools": _tools(),
            "tables": [{"name": name, "title": title} for name, title in TABLES],
            "cli": CLI,
        },
    }


API = (1, 12)  # the version of the core plugin API the plugin is written for


def manifest() -> dict:
    """The manifest, once this hub serves the version of the API the plugin is written for."""
    from evo_agents.hub.server import core_plugin_api as hub

    hub.require(*API)
    return _manifest()


__all__ = ["manifest"]
