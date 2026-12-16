"""What the routes of ops take and answer, and what ``evo-agents hub ops --json`` prints."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Severity = Literal["none", "warning", "critical"]
State = Literal["open", "acknowledged", "mitigated", "resolved"]
SetState = Literal["acknowledged", "mitigated", "resolved"]


class OpsAlert(BaseModel):
    fingerprint: str
    status: Literal["firing", "resolved"]
    severity: Severity
    summary: str | None
    starts_at: datetime | None
    ends_at: datetime | None


class OpsEvent(BaseModel):
    id: int
    at: datetime
    kind: str = Field(description="opened, escalated, firing, resolved, reopened, note, ack, agent_handed, ...")
    actor: str = Field(description="a member's login, alertmanager, hub or agent")
    body: str
    state: State | None = Field(description="the state the event moved the incident to, if any")
    run_id: int | None


class OpsIncidentSummary(BaseModel):
    ref: str = Field(description="OPS-<n>, numbered in the project")
    site: str
    alertname: str
    service: str
    instance: str
    severity: Severity
    state: State
    summary: str | None
    opened_at: datetime
    updated_at: datetime
    resolved_at: datetime | None
    acknowledged_at: datetime | None
    acknowledged_by: str | None
    agent_runs: list[int] = Field(description="the runs of the on-call agent handed this incident")


class OpsIncident(OpsIncidentSummary):
    alerts: list[OpsAlert]
    timeline: list[OpsEvent]
    link: str = Field(description="the incident's page on the hub's web")


class OpsNoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: str = Field(min_length=1, max_length=8000, description="what was done or found")
    state: SetState | None = Field(default=None, description="the state the note moves the incident to")
    needs_human: bool = Field(default=False, description="tell the project's admins the incident needs a person")


class OpsAckIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: str | None = Field(default=None, max_length=8000)


class OpsProbe(BaseModel):
    url: str
    expected: int
    ok: bool | None = Field(description="the last check's outcome; null before the first")
    failures: int = Field(description="checks failed in a row")
    status: int | None
    error: str | None
    checked_at: datetime | None


class OpsSite(BaseModel):
    code: str
    title: str
    heartbeat_at: datetime | None = Field(description="when its last Watchdog arrived")
    heartbeat_age_seconds: int | None
    heartbeat_minutes: int
    silent: bool = Field(description="its Watchdog is older than heartbeat_minutes")
    probes: list[OpsProbe]
    open_incidents: list[str] = Field(description="the refs of its incidents not resolved")


class OpsSiteToken(BaseModel):
    site: str
    token: str = Field(description="the bearer token Alertmanager of the site sends")
    url: str | None = Field(description="the webhook's URL on this hub")


__all__ = [
    "OpsAckIn",
    "OpsAlert",
    "OpsEvent",
    "OpsIncident",
    "OpsIncidentSummary",
    "OpsNoteIn",
    "OpsProbe",
    "OpsSite",
    "OpsSiteToken",
]
