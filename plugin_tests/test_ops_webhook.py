from __future__ import annotations

import secrets

import pytest

from tests.hub import pg

if not pg.DSN:
    pytest.skip(pg.SKIP_REASON, allow_module_level=True)

from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from evo_agents.hub.plugin.calls import CoreContext
from evo_agents.hub.server.app import create_app
from evo_agents.hub.tables import core as tables
from evo_core_plugins.ops import hooks, incidents
from evo_core_plugins.ops import tables as ops_tables
from tests.hub import live
from tests.hub.live import sql
from tests.hub.test_tasks_plugin import PROJECT, configure, enable, members, tasks_core  # noqa: F401

SECRET = "northwind-hook-secret-0123456789"
SITE = "lumen"
CONFIG = {
    "webhook_secret": SECRET,
    "sites": [{"code": SITE, "title": "Lumen College", "emails": ["it@lumen.example.org"]}],
    "auto_agent": False,
}


@pytest.fixture
def client(hub_db, tmp_path, github, tasks_core):  # noqa: F811
    config = live.hub_config(
        hub_db, tmp_path, github, public_url="https://hub.test", secrets_key=secrets.token_bytes(32)
    )
    with TestClient(create_app(config), base_url="https://hub.test") as client:
        yield client


@pytest.fixture(autouse=True)
def limiter(monkeypatch):
    fresh = hooks.Limiter()
    monkeypatch.setattr(hooks, "LIMITER", fresh)
    return fresh


@pytest.fixture
def ops(client, members):  # noqa: F811
    enable(client, members["owner"], "ops")
    configure(client, members["owner"], "ops", CONFIG)
    return members


def token(site: str = SITE, project: str = PROJECT, secret: str = SECRET) -> str:
    return hooks.site_token(secret, project, site)


def alert(
    name: str = "EvoDiskFull",
    status: str = "firing",
    *,
    severity: str = "critical",
    service: str = "django-web",
    instance: str = "web-1:9100",
    fingerprint: str | None = None,
    summary: str = "Disk / is 93% full",
    **labels,
) -> dict:
    return {
        "status": status,
        "labels": {
            "alertname": name,
            "severity": severity,
            "service": service,
            "instance": instance,
            "school": "lumen",
            **labels,
        },
        "annotations": {"summary": summary, "level": severity, "description": "inode table of /dev/sda1"},
        "startsAt": "2026-12-16T08:33:00.123456789Z",
        "endsAt": "0001-01-01T00:00:00Z" if status == "firing" else "2026-12-16T09:10:00Z",
        "generatorURL": "http://prometheus:9090/graph",
        "fingerprint": fingerprint or f"{name}-{instance}".lower(),
    }


def notification(*alerts: dict, status: str = "firing") -> dict:
    return {
        "version": "4",
        "status": status,
        "receiver": "hub",
        "groupKey": '{}:{alertname="EvoDiskFull"}',
        "truncatedAlerts": 0,
        "groupLabels": {"alertname": "EvoDiskFull"},
        "commonLabels": {"school": "lumen"},
        "commonAnnotations": {},
        "externalURL": "http://alertmanager:9093",
        "alerts": list(alerts),
    }


def post(client, body, *, site: str = SITE, project: str = PROJECT, bearer: str | None = None, **more):
    given = token(site, project) if bearer is None else bearer
    headers = {"Authorization": f"Bearer {given}"} if given else {}
    return client.post(f"/v1/hooks/ops/{project}/alertmanager/{site}", json=body, headers=headers, **more)


def accepted(answer) -> dict:
    assert answer.status_code == 202, answer.text
    return answer.json()


def rows(db, *columns, where=()) -> list[tuple]:
    i = ops_tables.incidents
    return sql(db, select(*columns).where(*where).order_by(i.c.number))


def incident_rows(db) -> list[tuple]:
    i = ops_tables.incidents
    return rows(db, i.c.number, i.c.site, i.c.alertname, i.c.service, i.c.instance, i.c.severity, i.c.state)


def timeline(db, number: int, *, every: bool = False) -> list[str]:
    i, e = ops_tables.incidents, ops_tables.events
    query = select(e.c.kind).join(i, i.c.id == e.c.incident_id).where(i.c.number == number).order_by(e.c.id)
    return [kind for (kind,) in sql(db, query) if every or kind not in ("notice", "email")]


def written(db) -> int:
    counted = 0
    for table in (ops_tables.sites, ops_tables.incidents, ops_tables.events):
        counted += sql(db, select(func.count()).select_from(table))[0][0]
    return counted


def project_id(db) -> int:
    return sql(db, select(tables.projects.c.id).where(tables.projects.c.name == PROJECT))[0][0]


def context(client, db) -> CoreContext:
    return CoreContext("ops", client.app.state.engine, client.app.state.config, PROJECT, project_id(db))


def test_ops_token_is_the_hex_hmac_of_project_and_site():
    import hashlib
    import hmac

    expected = hmac.new(SECRET.encode(), f"{PROJECT}:{SITE}".encode(), hashlib.sha256).hexdigest()
    assert token() == expected and expected == expected.lower() and len(expected) == 64


def test_ops_webhook_takes_the_sites_token_and_answers_202(client, ops, hub_db):
    found = accepted(post(client, notification(alert())))
    assert found == {"accepted": 1, "incidents": ["OPS-1"]}
    assert incident_rows(hub_db) == [(1, SITE, "EvoDiskFull", "django-web", "web-1:9100", "critical", "open")]
    assert timeline(hub_db, 1) == ["opened"]


@pytest.mark.parametrize(
    "bearer",
    ["", "wrong", token("other"), token(SITE, "another-project"), token(SITE, PROJECT, "another-secret")],
)
def test_ops_webhook_refuses_a_missing_or_wrong_token_with_404_and_writes_nothing(client, ops, hub_db, bearer):
    answer = post(client, notification(alert()), bearer=bearer or "")
    assert answer.status_code == 404 and answer.json()["message"] == hooks.NOT_FOUND
    assert written(hub_db) == 0


def test_ops_webhook_refuses_a_site_not_in_the_config(client, ops, hub_db):
    answer = post(client, notification(alert()), site="northwind")
    assert answer.status_code == 404 and written(hub_db) == 0
    assert post(client, notification(alert()), site="../lumen").status_code == 404


def test_ops_webhook_refuses_a_project_that_does_not_enable_ops(client, members, hub_db):  # noqa: F811
    assert post(client, notification(alert())).status_code == 404
    assert post(client, notification(alert()), project="nowhere").status_code == 404
    assert written(hub_db) == 0


def test_ops_webhook_refuses_every_site_while_the_secret_is_unset(client, members, hub_db):  # noqa: F811
    enable(client, members["owner"], "ops")
    configure(client, members["owner"], "ops", {key: value for key, value in CONFIG.items() if key != "webhook_secret"})
    assert post(client, notification(alert()), bearer=token(secret="")).status_code == 404
    assert written(hub_db) == 0


def test_ops_watchdog_records_the_heartbeat_and_opens_nothing(client, ops, hub_db):
    found = accepted(post(client, notification(alert("Watchdog", severity="none", service="", instance=""))))
    assert found == {"accepted": 1, "incidents": []}
    s = ops_tables.sites
    ((code, beat),) = sql(hub_db, select(s.c.code, s.c.heartbeat_at))
    assert code == SITE and beat is not None
    assert incident_rows(hub_db) == []


def test_ops_alerts_of_one_key_share_an_incident_and_other_keys_get_their_own(client, ops, hub_db):
    first = alert(fingerprint="aaa1")
    again = alert(fingerprint="aaa2", summary="Disk / is 95% full")
    other = alert(instance="web-2:9100")
    found = accepted(post(client, notification(first, again, other)))
    assert found == {"accepted": 3, "incidents": ["OPS-1", "OPS-2"]}
    assert [row[4] for row in incident_rows(hub_db)] == ["web-1:9100", "web-2:9100"]
    assert timeline(hub_db, 1) == ["opened", "firing"]
    a = ops_tables.alerts
    assert sorted(f for (f,) in sql(hub_db, select(a.c.fingerprint))) == ["aaa1", "aaa2", "evodiskfull-web-2:9100"]
    i = ops_tables.incidents
    ((summary, group_key),) = rows(hub_db, i.c.summary, i.c.group_key, where=(i.c.number == 1,))
    assert summary == "Disk / is 95% full" and group_key == '{}:{alertname="EvoDiskFull"}'


def test_ops_a_warning_that_turns_critical_escalates_the_same_incident(client, ops, hub_db):
    accepted(post(client, notification(alert(severity="warning", fingerprint="w"))))
    assert incident_rows(hub_db)[0][5:] == ("warning", "open")
    assert accepted(post(client, notification(alert(severity="critical", fingerprint="c"))))["incidents"] == ["OPS-1"]
    assert incident_rows(hub_db) == [(1, SITE, "EvoDiskFull", "django-web", "web-1:9100", "critical", "open")]
    assert timeline(hub_db, 1) == ["opened", "firing", "escalated"]


def test_ops_the_incident_resolves_once_none_of_its_alerts_fires(client, ops, hub_db):
    accepted(post(client, notification(alert(fingerprint="a"), alert(fingerprint="b"))))
    accepted(post(client, notification(alert(status="resolved", fingerprint="a"), status="resolved")))
    assert incident_rows(hub_db)[0][6] == "open"
    found = accepted(post(client, notification(alert(status="resolved", fingerprint="b"), status="resolved")))
    assert found["incidents"] == ["OPS-1"] and incident_rows(hub_db)[0][6] == "resolved"
    assert timeline(hub_db, 1)[-1] == "resolved"
    i = ops_tables.incidents
    assert rows(hub_db, i.c.resolved_at)[0][0] is not None
    late = accepted(post(client, notification(alert(status="resolved", instance="web-9"), status="resolved")))
    assert late == {"accepted": 1, "incidents": []}


def test_ops_an_alert_resolved_after_its_incident_was_closed_stops_firing_and_reopens_nothing(client, ops, hub_db):
    accepted(post(client, notification(alert(fingerprint="a"))))
    i, a = ops_tables.incidents, ops_tables.alerts
    with live.engine(hub_db).begin() as conn:
        conn.execute(update(i).values(state="resolved", resolved_at=func.now()))
    late = accepted(post(client, notification(alert(status="resolved", fingerprint="a"), status="resolved")))
    assert late == {"accepted": 1, "incidents": []}
    with live.engine(hub_db).connect() as conn:
        assert conn.execute(select(a.c.status)).all() == [("resolved",)]
    assert [row[6] for row in incident_rows(hub_db)] == ["resolved"]
    assert timeline(hub_db, 1)[-1] == "opened"


def test_ops_firing_again_within_30_minutes_reopens_and_later_opens_a_new_incident(client, ops, hub_db):
    accepted(post(client, notification(alert())))
    accepted(post(client, notification(alert(status="resolved"), status="resolved")))
    assert accepted(post(client, notification(alert())))["incidents"] == ["OPS-1"]
    assert incident_rows(hub_db)[0][6] == "open" and timeline(hub_db, 1)[-1] == "reopened"
    accepted(post(client, notification(alert(status="resolved"), status="resolved")))
    i = ops_tables.incidents
    with live.engine(hub_db).begin() as conn:
        conn.execute(update(i).values(resolved_at=i.c.resolved_at - incidents.REOPEN_WINDOW - timedelta(minutes=1)))
    assert accepted(post(client, notification(alert())))["incidents"] == ["OPS-2"]
    assert [row[6] for row in incident_rows(hub_db)] == ["resolved", "open"]


def test_ops_webhook_takes_at_most_one_mebibyte(client, ops, hub_db):
    big = notification(alert(summary="x" * (hooks.MAX_BODY_BYTES + 10)))
    answer = post(client, big)
    assert answer.status_code == 413 and written(hub_db) == 0
    assert post(client, big, bearer="wrong").status_code == 404


def test_ops_webhook_takes_at_most_120_a_minute_per_site(client, ops, hub_db, monkeypatch):
    assert hooks.PER_MINUTE == 120 and hooks.Limiter().per_minute == 120
    monkeypatch.setattr(hooks, "LIMITER", hooks.Limiter(3))
    for _ in range(3):
        accepted(post(client, notification()))
    assert post(client, notification()).status_code == 429
    assert post(client, notification(), bearer="wrong").status_code == 404
    limiter = hooks.Limiter(2)
    assert limiter.take(("p", "s"), 0) and limiter.take(("p", "s"), 1) and not limiter.take(("p", "s"), 2)
    assert limiter.take(("p", "other"), 2) and limiter.take(("p", "s"), 60.5)


def test_ops_webhook_refuses_a_body_that_is_not_a_json_object(client, ops, hub_db):
    headers = {"Authorization": f"Bearer {token()}", "Content-Type": "application/json"}
    url = f"/v1/hooks/ops/{PROJECT}/alertmanager/{SITE}"
    assert client.post(url, content=b"not json", headers=headers).status_code == 422
    assert client.post(url, json=[1, 2], headers=headers).status_code == 422
    assert written(hub_db) == 0


def test_ops_read_alerts_keeps_the_labels_it_uses_and_reads_alertmanager_times():
    found = incidents.read_alerts(notification(alert(severity="info"), {"labels": {}}, "junk"))
    (one,) = found
    assert (one.alertname, one.severity, one.service, one.instance) == (
        "EvoDiskFull",
        "none",
        "django-web",
        "web-1:9100",
    )
    assert one.starts_at.isoformat() == "2026-12-16T08:33:00.123456+00:00" and one.ends_at is None
    assert incidents.level("page") == "warning" and incidents.level("CRITICAL") == "critical"
