from __future__ import annotations

import json

import pytest

from tests.hub import pg

if not pg.DSN:
    pytest.skip(pg.SKIP_REASON, allow_module_level=True)

from dataclasses import replace

from sqlalchemy import select

from evo_agents.hub.server import core_plugin_api as hub_api
from evo_agents.hub.tables import core as tables
from evo_core_plugins.ops import API, agent, manifest, tools
from evo_core_plugins.ops import tables as ops_tables
from plugin_tests.test_ops_notify import notices
from plugin_tests.test_ops_webhook import (  # noqa: F401
    CONFIG,
    accepted,
    alert,
    client,
    context,
    limiter,
    notification,
    post,
    timeline,
)
from tests.hub import live
from tests.hub.live import sql
from tests.hub.test_mcp import call
from tests.hub.test_plugin_points import rpc, tool_names
from tests.hub.test_tasks_plugin import PROJECT, configure, enable, members, tasks_core  # noqa: F401

ON_CALL = {**CONFIG, "auto_agent": True}
BASE = f"/v1/x/ops/{PROJECT}"


def ok(answer, status: int = 200):
    assert answer.status_code == status, answer.text
    return answer.json()


def put_type(client, headers) -> dict:
    body = {"run_as": "alice", "daily_usd": 5}
    return ok(client.put(f"/v1/projects/{PROJECT}/agent-types/ops/{agent.ONCALL}", json=body, headers=headers))


@pytest.fixture
def ops(client, members):  # noqa: F811
    enable(client, members["owner"], "ops")
    configure(client, members["owner"], "ops", ON_CALL)
    return members


@pytest.fixture
def oncall(client, ops) -> dict:
    put_type(client, ops["owner"])
    return ops


def incident(client, headers, ref: str = "OPS-1") -> dict:
    return ok(client.get(f"{BASE}/incidents/{ref}", headers=headers))


def run_row(db, run_id: int) -> dict:
    r = tables.runs
    found = sql(db, select(r.c.kind, r.c.state, r.c.title, r.c.request).where(r.c.id == run_id))
    return dict(zip(("kind", "state", "title", "request"), found[0], strict=True))


def task_runs(db) -> int:
    r = tables.runs
    return len(sql(db, select(r.c.id).where(r.c.kind == "task")))


def result(client, db, run_id: int, state: str = "done", **more) -> dict:
    payload = {"project": PROJECT, "task_id": run_id, "run_id": run_id, "agent_type": agent.ONCALL, "state": state}
    params = {"event": "task.result", "kind": "task.result", "project": PROJECT, "payload": {**payload, **more}}
    return client.portal.call(lambda: agent.on_task_result(params, context(client, db)))


def mcp(client, headers, name: str, arguments: dict | None = None) -> tuple:
    found = rpc(client, headers, call(9, name, arguments or {}))
    text = found["content"][0]["text"]
    return (text if found["isError"] else json.loads(text)), found["isError"]


def test_ops_manifest_contributes_its_webhook_job_agent_type_tools_and_commands():
    found = manifest()
    contributes = found["contributes"]
    assert (found["id"], found["version"], found["publisher"], found["tier"]) == ("ops", "1.0.1", "evo-agents", "core")
    assert found["permissions"] == [] and API == (1, 12)
    routes = {route["name"]: route for route in contributes["routes"]}
    assert set(routes) == {"ops", "hooks"} and routes["hooks"]["prefix"] == "" and "prefix" not in routes["ops"]
    assert [(job["name"], job["cron"]) for job in contributes["jobs"]] == [("watch", "* * * * *")]
    assert [kind["name"] for kind in contributes["notice_kinds"]] == ["ops_incident", "ops_needs_human"]
    (oncall,) = contributes["agent_types"]
    assert (oncall["name"], oncall["title"], oncall["profile"]["handle"]) == ("oncall", "On-call", "oncall")
    assert oncall["events"] == ["results"] and "ops-incident" in oncall["profile"]["instructions"]
    assert {e["name"]: e["on"] for e in contributes["events"]} == {"results": ["task.result"]}
    assert [t["name"] for t in contributes["mcp_tools"]] == ["incidents", "incident", "note", "resolve"]
    assert [t["name"] for t in contributes["tables"]] == list(ops_tables.NAMES)
    assert {c["name"] for c in contributes["cli"]} == {
        "incidents",
        "show",
        "ack",
        "note",
        "resolve",
        "sites",
        "site-token",
    }
    secret = {name for name, field in found["config"]["properties"].items() if field.get("x-secret")}
    assert secret == {"webhook_secret", "mailgun_api_key"}
    assert all(field.get("type") == "string" for name, field in found["config"]["properties"].items() if name in secret)
    assert hub_api.plugin("evo_core_plugins.ops.hooks").id == "ops"


def test_ops_its_migration_makes_the_tables_its_metadata_holds(client, ops, hub_db):
    with live.engine(hub_db).begin() as conn:
        assert hub_api.adopt_tables(conn, ops_tables.metadata, list(ops_tables.NAMES)) == []


def test_ops_a_new_critical_incident_is_handed_to_oncall_once(client, oncall, hub_db):
    accepted(post(client, notification(alert(severity="warning", fingerprint="w"))))
    assert incident(client, oncall["eve"])["agent_runs"] == []
    accepted(post(client, notification(alert(severity="critical", fingerprint="c"))))
    shown = incident(client, oncall["eve"])
    (run_id,) = shown["agent_runs"]
    row = run_row(hub_db, run_id)
    assert row["kind"] == "task" and row["title"] == "ops OPS-1: lumen: EvoDiskFull (django-web)"
    assert "OPS-1" in json.dumps(row["request"]) and "ops__incident" in json.dumps(row["request"])
    handed = [e for e in shown["timeline"] if e["kind"] == "agent_handed"]
    assert len(handed) == 1 and handed[0]["run_id"] == run_id and handed[0]["actor"] == "hub"
    accepted(post(client, notification(alert(severity="critical", fingerprint="c2"))))
    accepted(post(client, notification(alert(status="resolved", fingerprint="c"), status="resolved")))
    assert incident(client, oncall["eve"])["agent_runs"] == [run_id] and task_runs(hub_db) == 1


def test_ops_a_warning_is_handed_only_with_auto_warning(client, oncall, hub_db):
    accepted(post(client, notification(alert(severity="warning"))))
    assert task_runs(hub_db) == 0
    configure(client, oncall["owner"], "ops", {**ON_CALL, "auto_warning": True})
    accepted(post(client, notification(alert(severity="warning", instance="web-2"))))
    assert task_runs(hub_db) == 1 and len(incident(client, oncall["eve"], "OPS-2")["agent_runs"]) == 1
    assert incident(client, oncall["eve"])["agent_runs"] == []


def test_ops_with_auto_agent_off_nothing_is_handed(client, oncall, hub_db):
    configure(client, oncall["owner"], "ops", {**ON_CALL, "auto_agent": False})
    accepted(post(client, notification(alert())))
    assert task_runs(hub_db) == 0 and "agent_handed" not in timeline(hub_db, 1)


def test_ops_an_incident_the_type_cannot_take_needs_a_person(client, ops, hub_db):
    accepted(post(client, notification(alert())))
    shown = incident(client, ops["eve"])
    (handed,) = [e for e in shown["timeline"] if e["kind"] == "agent_handed"]
    assert shown["agent_runs"] == [] and handed["body"].startswith("Không giao được cho agent oncall")
    ((login, title, link, details),) = notices(hub_db, "ops_needs_human")
    assert login == "owner" and title.startswith("OPS-1 cần người") and details["event"] == "needs_human"


def test_ops_task_result_goes_on_the_timeline_once_and_a_failed_run_needs_a_person(client, oncall, hub_db):
    accepted(post(client, notification(alert())))
    accepted(post(client, notification(alert(instance="web-2"))))
    (first,) = incident(client, oncall["eve"])["agent_runs"]
    (second,) = incident(client, oncall["eve"], "OPS-2")["agent_runs"]
    assert result(client, hub_db, first) == {"incident": "OPS-1", "state": "done"}
    assert result(client, hub_db, first) == {"incident": "OPS-1", "seen": True}
    done = [e for e in incident(client, oncall["eve"])["timeline"] if e["kind"] == "agent_result"]
    assert [(e["actor"], e["run_id"], e["body"]) for e in done] == [("agent", first, f"Run {first}: done")]
    assert notices(hub_db, "ops_needs_human") == []
    assert result(client, hub_db, second, "failed", failure_cause="no_worker")["state"] == "failed"
    ((login, title, _, details),) = notices(hub_db, "ops_needs_human")
    assert login == "owner" and title.startswith("OPS-2 cần người") and details["ref"] == "OPS-2"
    assert result(client, hub_db, 999_999) == {"incident": None}
    assert client.portal.call(lambda: agent.on_task_result({"payload": {"agent_type": "writer"}}, None)) == {}


def test_ops_tools_answer_what_the_routes_answer_and_writers_write(client, oncall, hub_db):
    accepted(post(client, notification(alert())))
    alice, eve = oncall["alice"], oncall["eve"]
    assert {"ops__incidents", "ops__incident", "ops__note", "ops__resolve"} <= set(tool_names(client, eve))
    listed, error = mcp(client, eve, "ops__incidents", {"site": "lumen"})
    assert not error and listed == ok(client.get(f"{BASE}/incidents", params={"site": "lumen"}, headers=eve))
    one, _ = mcp(client, eve, "ops__incident", {"ref": "ops-1"})
    assert one == incident(client, eve)
    text, error = mcp(client, eve, "ops__note", {"ref": "OPS-1", "body": "looked"})
    assert error and "writer" in text
    moved, error = mcp(client, alice, "ops__note", {"ref": "OPS-1", "body": "df -h: / at 93%", "state": "mitigated"})
    assert not error and moved["state"] == "mitigated"
    assert (moved["timeline"][-1]["kind"], moved["timeline"][-1]["actor"]) == ("note", "alice")
    text, error = mcp(client, eve, "ops__incident", {"ref": "OPS-9"})
    assert error and "no incident OPS-9" in text
    closed, error = mcp(client, alice, "ops__resolve", {"ref": "OPS-1", "body": "rotated the logs"})
    assert not error and closed["state"] == "resolved" and closed["resolved_at"]
    assert [d[3]["event"] for d in notices(hub_db)] == ["opened", "resolved"]
    listed, _ = mcp(client, eve, "ops__incidents", {"all": True})
    assert [item["ref"] for item in listed] == ["OPS-1"]


def test_ops_the_oncall_agent_notes_as_agent_and_may_ask_for_a_person(client, oncall, hub_db):
    accepted(post(client, notification(alert())))
    (run_id,) = incident(client, oncall["eve"])["agent_runs"]
    in_run = replace(context(client, hub_db), run_id=run_id)
    arguments = {
        "ref": "OPS-1",
        "body": "ssh web-1 df -h: / at 93%; journal vacuum needs a person",
        "needs_human": True,
    }
    answered = client.portal.call(lambda: tools.note({"arguments": arguments}, in_run))
    assert not answered["is_error"], answered
    noted = json.loads(answered["content"][0]["text"])["timeline"]
    assert [(e["kind"], e["actor"]) for e in noted if e["kind"] == "note"] == [("note", "agent")]
    ((_, title, _, _),) = notices(hub_db, "ops_needs_human")
    assert title.startswith("OPS-1 cần người")
    resolved = client.portal.call(lambda: tools.resolve({"arguments": {"ref": "OPS-1", "body": "freed 4 GB"}}, in_run))
    shown = json.loads(resolved["content"][0]["text"])
    (closing,) = [e for e in shown["timeline"] if e["state"] == "resolved"]
    assert shown["state"] == "resolved" and (closing["kind"], closing["actor"]) == ("note", "agent")
