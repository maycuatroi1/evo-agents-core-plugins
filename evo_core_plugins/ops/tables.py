"""The tables of the core plugin ops, in its own metadata (``schema.metadata`` of its manifest), made by its own chain
of migrations (``migrations``); their keys point at the hub's projects alone (``HUB_KEYS``)."""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    PrimaryKeyConstraint,
    Table,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB

from evo_agents.hub.server import core_plugin_api as hub

SEVERITIES = ("none", "warning", "critical")
STATES = ("open", "acknowledged", "mitigated", "resolved")
EVENT_KINDS = (
    "opened",
    "escalated",
    "firing",
    "resolved",
    "reopened",
    "note",
    "ack",
    "agent_handed",
    "agent_result",
    "email",
    "notice",
    "probe",
)

metadata = hub.plugin_metadata()


def _stamp(name: str) -> Column:
    return Column(name, DateTime(timezone=True), nullable=False, server_default=func.now())


def _key(table: str, column: str, target: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint([column], [f"{target}.id"], ondelete="CASCADE", name=f"{table}_{column}_fkey")


sites = Table(
    "ops_sites",
    metadata,
    Column("id", BigInteger, Identity(always=True), nullable=False),
    Column("project_id", BigInteger, nullable=False),
    Column("code", Text, nullable=False),
    Column("heartbeat_at", DateTime(timezone=True)),
    Column("probes", JSONB, nullable=False, server_default="{}"),
    _stamp("created_at"),
    _stamp("updated_at"),
    _key("ops_sites", "project_id", "projects"),
    PrimaryKeyConstraint("id", name="ops_sites_pkey"),
    UniqueConstraint("project_id", "code", name="ops_sites_code_key"),
)

incidents = Table(
    "ops_incidents",
    metadata,
    Column("id", BigInteger, Identity(always=True), nullable=False),
    Column("project_id", BigInteger, nullable=False),
    Column("number", Integer, nullable=False),
    Column("site", Text, nullable=False),
    Column("alertname", Text, nullable=False),
    Column("service", Text, nullable=False, server_default=""),
    Column("instance", Text, nullable=False, server_default=""),
    Column("severity", Text, nullable=False),
    Column("state", Text, nullable=False, server_default="open"),
    Column("summary", Text),
    Column("group_key", Text),
    _stamp("opened_at"),
    _stamp("updated_at"),
    Column("resolved_at", DateTime(timezone=True)),
    Column("acknowledged_at", DateTime(timezone=True)),
    Column("acknowledged_by", Text),
    Column("agent_runs", JSONB, nullable=False, server_default="[]"),
    Column("handed_at", DateTime(timezone=True)),
    Column("told_at", DateTime(timezone=True)),
    Column("mail_due", Text),
    Column("mail_due_at", DateTime(timezone=True)),
    Column("emailed_at", DateTime(timezone=True)),
    Column("emailed_severity", Text),
    Column("emailed_state", Text),
    _key("ops_incidents", "project_id", "projects"),
    PrimaryKeyConstraint("id", name="ops_incidents_pkey"),
    UniqueConstraint("project_id", "number", name="ops_incidents_number_key"),
    Index("ops_incidents_key_idx", "project_id", "site", "alertname", "service", "instance"),
    Index("ops_incidents_state_idx", "project_id", "state"),
)

alerts = Table(
    "ops_alerts",
    metadata,
    Column("id", BigInteger, Identity(always=True), nullable=False),
    Column("incident_id", BigInteger, nullable=False),
    Column("fingerprint", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("severity", Text, nullable=False),
    Column("starts_at", DateTime(timezone=True)),
    Column("ends_at", DateTime(timezone=True)),
    Column("summary", Text),
    _stamp("updated_at"),
    _key("ops_alerts", "incident_id", "ops_incidents"),
    PrimaryKeyConstraint("id", name="ops_alerts_pkey"),
    UniqueConstraint("incident_id", "fingerprint", name="ops_alerts_fingerprint_key"),
)

events = Table(
    "ops_incident_events",
    metadata,
    Column("id", BigInteger, Identity(always=True), nullable=False),
    Column("incident_id", BigInteger, nullable=False),
    Column("at", DateTime(timezone=True), nullable=False),
    Column("kind", Text, nullable=False),
    Column("actor", Text, nullable=False),
    Column("body", Text, nullable=False, server_default=""),
    Column("state", Text),
    Column("run_id", BigInteger),
    _key("ops_incident_events", "incident_id", "ops_incidents"),
    PrimaryKeyConstraint("id", name="ops_incident_events_pkey"),
    Index("ops_incident_events_incident_idx", "incident_id", "id"),
)

NAMES = tuple(table.name for table in (sites, incidents, alerts, events))
