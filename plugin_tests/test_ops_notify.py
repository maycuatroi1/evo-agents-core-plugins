from __future__ import annotations

from urllib.parse import parse_qs

import pytest

from tests.hub import pg

if not pg.DSN:
    pytest.skip(pg.SKIP_REASON, allow_module_level=True)

import base64
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import select

from evo_agents.hub.tables import core as tables
from evo_core_plugins.ops import alerting, mail, watch
from evo_core_plugins.ops import tables as ops_tables
from plugin_tests.test_ops_webhook import (  # noqa: F401
    CONFIG,
    SITE,
    accepted,
    alert,
    client,
    context,
    limiter,
    notification,
    post,
    timeline,
)
from tests.hub.live import sql
from tests.hub.test_tasks_plugin import PROJECT, configure, enable, members, tasks_core  # noqa: F401

MAILING = {
    **CONFIG,
    "mailgun_api_key": "key-northwind-test",
    "mailgun_domain": "mg.northwind.example.org",
    "mail_from": "Ops <ops@mg.northwind.example.org>",
    "mail_to": ["oncall@northwind.example.org"],
}
PAGE = f"https://hub.test/p/{PROJECT}/x/ops/incidents/OPS-1"


class Mailgun:
    def __init__(self):
        self.sent: list[dict] = []
        self.status = 200

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.status >= 300:
            return httpx.Response(self.status, json={"message": "down"})
        form = {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
        scheme, _, given = request.headers["authorization"].partition(" ")
        self.sent.append({"url": str(request.url), "auth": (scheme, base64.b64decode(given).decode()), **form})
        return httpx.Response(200, json={"id": f"<{len(self.sent)}@mg>", "message": "Queued. Thank you."})


@pytest.fixture
def mailgun(monkeypatch) -> Mailgun:
    fake = Mailgun()
    monkeypatch.setattr(mail, "TRANSPORT", httpx.MockTransport(fake.handle))
    return fake


@pytest.fixture
def ops(client, members, mailgun):  # noqa: F811
    enable(client, members["owner"], "ops")
    configure(client, members["owner"], "ops", MAILING)
    return members


def notices(db, kind: str = "ops_incident") -> list[tuple]:
    n, u = tables.notifications, tables.users
    query = (
        select(u.c.login, n.c.title, n.c.link, n.c.details)
        .join(u, u.c.id == n.c.user_id)
        .where(n.c.notice_kind == kind)
        .order_by(n.c.id)
    )
    return sql(db, query)


def tick(client, db, minutes: int) -> dict:
    now = datetime.now(UTC) + timedelta(minutes=minutes)
    return client.portal.call(lambda: watch.sweep(context(client, db), [PROJECT], now=now))


def due(db) -> list[str | None]:
    i = ops_tables.incidents
    return [value for (value,) in sql(db, select(i.c.mail_due).order_by(i.c.number))]


def subjects(mailgun: Mailgun) -> list[str]:
    return [sent["subject"] for sent in mailgun.sent]


def test_ops_a_new_incident_sends_one_notice_and_one_mail_with_only_what_it_may_say(client, ops, hub_db, mailgun):
    secret_labels = {"team": "northwind-dba", "db_host": "10.20.30.40"}
    accepted(post(client, notification(alert(**secret_labels))))
    ((sent),) = mailgun.sent
    assert sent["url"] == "https://api.mailgun.net/v3/mg.northwind.example.org/messages"
    assert sent["auth"] == ("Basic", "api:key-northwind-test")
    assert sent["from"] == "Ops <ops@mg.northwind.example.org>"
    assert sent["to"] == "oncall@northwind.example.org, it@lumen.example.org"
    assert sent["subject"] == "[Nghiêm trọng] lumen: EvoDiskFull (django-web)"
    text = sent["text"]
    for line in (
        "Sự cố mới",
        "Mã: OPS-1",
        "Cảnh báo: EvoDiskFull",
        "Mức: Nghiêm trọng",
        "Site: lumen",
        "Máy: web-1:9100",
        "Dịch vụ: django-web",
        "Tóm tắt: Disk / is 93% full",
        f"Xem: {PAGE}",
    ):
        assert line in text
    for kept_out in ("northwind-dba", "10.20.30.40", "inode table", "prometheus", "school", "alertmanager:9093"):
        assert kept_out not in text and kept_out not in sent["subject"]
    ((login, title, link, details),) = notices(hub_db)
    assert login == "owner" and link == f"/p/{PROJECT}/x/ops/incidents/OPS-1"
    assert title == "OPS-1 [Nghiêm trọng] lumen: EvoDiskFull (django-web)"
    assert details["event"] == "opened" and details["ref"] == "OPS-1" and details["group"] == "OPS-1"
    assert timeline(hub_db, 1, every=True) == ["opened", "notice", "email"]
    assert due(hub_db) == [None]


def test_ops_mails_an_incident_once_in_30_minutes_unless_its_level_changes_or_it_resolves(client, ops, hub_db, mailgun):
    accepted(post(client, notification(alert(severity="warning", fingerprint="w1"))))
    accepted(post(client, notification(alert(severity="warning", fingerprint="w2"))))
    assert subjects(mailgun) == ["[Cảnh báo] lumen: EvoDiskFull (django-web)"]
    accepted(post(client, notification(alert(severity="critical", fingerprint="c1"))))
    assert subjects(mailgun)[1] == "[Nghiêm trọng] lumen: EvoDiskFull (django-web)"
    assert mailgun.sent[1]["text"].startswith("Tăng mức\n")
    resolved = [alert(status="resolved", fingerprint=f) for f in ("w1", "w2", "c1")]
    accepted(post(client, notification(*resolved, status="resolved")))
    assert subjects(mailgun)[2] == "[Đã hết] lumen: EvoDiskFull (django-web)"
    assert "Kết thúc: " in mailgun.sent[2]["text"]
    assert [d[0] for d in notices(hub_db)] == ["owner"] * 3
    assert [d[3]["event"] for d in notices(hub_db)] == ["opened", "escalated", "resolved"]
    accepted(post(client, notification(alert(severity="critical", fingerprint="c1"))))
    assert len(mailgun.sent) == 3 and due(hub_db) == ["reopened"]
    assert tick(client, hub_db, 10)["projects"][PROJECT]["waiting"] == 1 and len(mailgun.sent) == 3
    tick(client, hub_db, 31)
    assert len(mailgun.sent) == 4 and mailgun.sent[3]["text"].startswith("Mở lại\n") and due(hub_db) == [None]


def test_ops_a_mail_that_fails_waits_for_the_next_tick(client, ops, hub_db, mailgun):
    mailgun.status = 503
    accepted(post(client, notification(alert())))
    assert mailgun.sent == [] and due(hub_db) == ["opened"]
    assert "email" not in timeline(hub_db, 1, every=True)
    assert tick(client, hub_db, 0)["projects"][PROJECT]["failed"] == 1
    mailgun.status = 200
    assert tick(client, hub_db, 1)["projects"][PROJECT]["sent"] == 1
    assert subjects(mailgun) == ["[Nghiêm trọng] lumen: EvoDiskFull (django-web)"] and due(hub_db) == [None]


def test_ops_mail_of_a_site_stops_at_its_hourly_cap(client, ops, hub_db, mailgun, monkeypatch):
    assert alerting.MAILS_PER_SITE_HOUR == 20
    monkeypatch.setattr(alerting, "MAILS_PER_SITE_HOUR", 2)
    for host in ("web-1", "web-2", "web-3"):
        accepted(post(client, notification(alert(instance=host))))
    assert len(mailgun.sent) == 2 and due(hub_db) == [None, None, "opened"]


def test_ops_reminds_an_unacknowledged_critical_incident_every_30_minutes(client, ops, hub_db, mailgun):
    accepted(post(client, notification(alert())))
    accepted(post(client, notification(alert(severity="warning", instance="web-2"))))
    assert tick(client, hub_db, 20)["projects"][PROJECT]["reminded"] == []
    assert tick(client, hub_db, 31)["projects"][PROJECT]["reminded"] == ["OPS-1"]
    reminded = notices(hub_db)[-1]
    assert reminded[1].startswith("OPS-1 Nhắc lại: chưa ai nhận: [Nghiêm trọng]") and reminded[3]["event"] == "reminder"
    assert subjects(mailgun)[-1] == "Nhắc lại: chưa ai nhận: [Nghiêm trọng] lumen: EvoDiskFull (django-web)"
    acked = client.post(f"/v1/x/ops/{PROJECT}/incidents/OPS-1/ack", json={}, headers=ops["alice"])
    assert acked.status_code == 200 and acked.json()["state"] == "acknowledged"
    assert tick(client, hub_db, 95)["projects"][PROJECT]["reminded"] == []


def test_ops_without_a_mail_account_drops_the_mail_it_would_send(client, members, hub_db, mailgun):  # noqa: F811
    enable(client, members["owner"], "ops")
    configure(client, members["owner"], "ops", CONFIG)
    accepted(post(client, notification(alert())))
    assert mailgun.sent == [] and due(hub_db) == [None] and len(notices(hub_db)) == 1


def test_ops_an_incident_of_level_none_tells_nobody(client, ops, hub_db, mailgun):
    accepted(post(client, notification(alert("EvoBackupInfo", severity="none"))))
    assert mailgun.sent == [] and notices(hub_db) == [] and due(hub_db) == [None]
