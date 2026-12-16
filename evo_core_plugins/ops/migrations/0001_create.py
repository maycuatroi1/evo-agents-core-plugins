"""Create the four tables of ops, written out rather than made from ``tables.metadata``.

Revision ID: ops_0001
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "ops_0001"
down_revision = None
branch_labels = None
depends_on = None

TABLES = ("ops_sites", "ops_incidents", "ops_alerts", "ops_incident_events")


def _id() -> sa.Column:
    return sa.Column("id", sa.BigInteger, sa.Identity(always=True), nullable=False)


def _stamp(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def _key(table: str, column: str, target: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint([column], [f"{target}.id"], ondelete="CASCADE", name=f"{table}_{column}_fkey")


def upgrade() -> None:
    op.create_table(
        "ops_sites",
        _id(),
        sa.Column("project_id", sa.BigInteger, nullable=False),
        sa.Column("code", sa.Text, nullable=False),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True)),
        sa.Column("probes", JSONB, nullable=False, server_default="{}"),
        _stamp("created_at"),
        _stamp("updated_at"),
        _key("ops_sites", "project_id", "projects"),
        sa.PrimaryKeyConstraint("id", name="ops_sites_pkey"),
        sa.UniqueConstraint("project_id", "code", name="ops_sites_code_key"),
    )
    op.create_table(
        "ops_incidents",
        _id(),
        sa.Column("project_id", sa.BigInteger, nullable=False),
        sa.Column("number", sa.Integer, nullable=False),
        sa.Column("site", sa.Text, nullable=False),
        sa.Column("alertname", sa.Text, nullable=False),
        sa.Column("service", sa.Text, nullable=False, server_default=""),
        sa.Column("instance", sa.Text, nullable=False, server_default=""),
        sa.Column("severity", sa.Text, nullable=False),
        sa.Column("state", sa.Text, nullable=False, server_default="open"),
        sa.Column("summary", sa.Text),
        sa.Column("group_key", sa.Text),
        _stamp("opened_at"),
        _stamp("updated_at"),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True)),
        sa.Column("acknowledged_by", sa.Text),
        sa.Column("agent_runs", JSONB, nullable=False, server_default="[]"),
        sa.Column("handed_at", sa.DateTime(timezone=True)),
        sa.Column("told_at", sa.DateTime(timezone=True)),
        sa.Column("mail_due", sa.Text),
        sa.Column("mail_due_at", sa.DateTime(timezone=True)),
        sa.Column("emailed_at", sa.DateTime(timezone=True)),
        sa.Column("emailed_severity", sa.Text),
        sa.Column("emailed_state", sa.Text),
        _key("ops_incidents", "project_id", "projects"),
        sa.PrimaryKeyConstraint("id", name="ops_incidents_pkey"),
        sa.UniqueConstraint("project_id", "number", name="ops_incidents_number_key"),
    )
    op.create_index(
        "ops_incidents_key_idx", "ops_incidents", ["project_id", "site", "alertname", "service", "instance"]
    )
    op.create_index("ops_incidents_state_idx", "ops_incidents", ["project_id", "state"])
    op.create_table(
        "ops_alerts",
        _id(),
        sa.Column("incident_id", sa.BigInteger, nullable=False),
        sa.Column("fingerprint", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("severity", sa.Text, nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True)),
        sa.Column("ends_at", sa.DateTime(timezone=True)),
        sa.Column("summary", sa.Text),
        _stamp("updated_at"),
        _key("ops_alerts", "incident_id", "ops_incidents"),
        sa.PrimaryKeyConstraint("id", name="ops_alerts_pkey"),
        sa.UniqueConstraint("incident_id", "fingerprint", name="ops_alerts_fingerprint_key"),
    )
    op.create_table(
        "ops_incident_events",
        _id(),
        sa.Column("incident_id", sa.BigInteger, nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("actor", sa.Text, nullable=False),
        sa.Column("body", sa.Text, nullable=False, server_default=""),
        sa.Column("state", sa.Text),
        sa.Column("run_id", sa.BigInteger),
        _key("ops_incident_events", "incident_id", "ops_incidents"),
        sa.PrimaryKeyConstraint("id", name="ops_incident_events_pkey"),
    )
    op.create_index("ops_incident_events_incident_idx", "ops_incident_events", ["incident_id", "id"])


def downgrade() -> None:
    for name in reversed(TABLES):
        op.drop_table(name)
