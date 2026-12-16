from __future__ import annotations

import asyncio
import time

import pytest

from tests.hub import pg

if not pg.DSN:
    pytest.skip(pg.SKIP_REASON, allow_module_level=True)

import httpx

from evo_core_plugins.ops import settings, watch
from plugin_tests.test_ops_notify import tick
from plugin_tests.test_ops_webhook import (  # noqa: F401
    CONFIG,
    SITE,
    accepted,
    alert,
    client,
    context,
    incident_rows,
    limiter,
    notification,
    post,
    timeline,
)
from tests.hub.test_tasks_plugin import PROJECT, configure, enable, members, tasks_core  # noqa: F401

HEALTH = "https://lms.lumen.example.org/healthz"
PING = "https://lms.lumen.example.org/api/ping"
WATCHED = {
    **CONFIG,
    "sites": [
        {
            "code": SITE,
            "title": "Lumen College",
            "heartbeat_minutes": 5,
            "probes": [{"url": HEALTH}, {"url": PING, "status": 204, "timeout": 3}],
        }
    ],
}


class Site:
    def __init__(self):
        self.answers: dict[str, list] = {HEALTH: [], PING: []}
        self.asked: list[str] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.asked.append(url)
        planned = self.answers.get(url) or []
        given = planned.pop(0) if len(planned) > 1 else (planned[0] if planned else 200)
        if isinstance(given, Exception):
            raise given
        return httpx.Response(given)


@pytest.fixture
def site(monkeypatch) -> Site:
    fake = Site()
    fake.answers[PING] = [204]
    monkeypatch.setattr(watch, "TRANSPORT", httpx.MockTransport(fake.handle))
    return fake


@pytest.fixture
def ops(client, members, site):  # noqa: F811
    enable(client, members["owner"], "ops")
    configure(client, members["owner"], "ops", WATCHED)
    return members


def sites(client, headers) -> list[dict]:
    answer = client.get(f"/v1/x/ops/{PROJECT}/sites", headers=headers)
    assert answer.status_code == 200, answer.text
    return answer.json()


def watchdog() -> dict:
    return notification(alert("Watchdog", severity="none", service="", instance=""))


def test_ops_a_site_silent_past_its_heartbeat_opens_a_critical_incident_and_a_beat_resolves_it(
    client, ops, hub_db, site
):
    tick(client, hub_db, 30)
    assert incident_rows(hub_db) == []
    assert sites(client, ops["eve"])[0]["heartbeat_at"] is None
    accepted(post(client, watchdog()))
    tick(client, hub_db, 4)
    assert incident_rows(hub_db) == []
    assert tick(client, hub_db, 6)["projects"][PROJECT]["changed"] == ["OPS-1"]
    assert incident_rows(hub_db) == [(1, SITE, "OpsSiteSilent", "monitoring", "", "critical", "open")]
    shown = sites(client, ops["eve"])[0]
    assert shown["code"] == SITE and shown["open_incidents"] == ["OPS-1"] and not shown["silent"]
    tick(client, hub_db, 7)
    assert len(incident_rows(hub_db)) == 1
    assert accepted(post(client, watchdog()))["incidents"] == ["OPS-1"]
    assert incident_rows(hub_db)[0][6] == "resolved" and timeline(hub_db, 1) == ["opened", "resolved"]


def test_ops_a_probe_failing_twice_opens_an_incident_and_a_success_resolves_it(client, ops, hub_db, site):
    site.answers[HEALTH] = [502, 502, 200]
    tick(client, hub_db, 0)
    assert incident_rows(hub_db) == []
    probes = {probe["url"]: probe for probe in sites(client, ops["eve"])[0]["probes"]}
    assert (probes[HEALTH]["ok"], probes[HEALTH]["failures"], probes[HEALTH]["status"]) == (False, 1, 502)
    assert (probes[PING]["ok"], probes[PING]["expected"], probes[PING]["status"]) == (True, 204, 204)
    tick(client, hub_db, 1)
    assert incident_rows(hub_db) == [(1, SITE, "OpsProbeFailed", "monitoring", HEALTH, "critical", "open")]
    assert timeline(hub_db, 1) == ["opened", "probe"]
    tick(client, hub_db, 2)
    assert incident_rows(hub_db)[0][6] == "resolved" and timeline(hub_db, 1) == ["opened", "probe", "resolved", "probe"]
    assert sites(client, ops["eve"])[0]["probes"][0]["failures"] == 0


def test_ops_a_probe_that_does_not_answer_fails_with_its_error(client, ops, hub_db, site):
    site.answers[HEALTH] = [httpx.ConnectTimeout("no route")]
    tick(client, hub_db, 0)
    tick(client, hub_db, 1)
    shown = client.get(f"/v1/x/ops/{PROJECT}/incidents/OPS-1", headers=ops["eve"]).json()
    assert shown["alertname"] == "OpsProbeFailed" and "ConnectTimeout" in shown["summary"]


def test_ops_probes_run_at_once_within_their_timeout():
    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.3)
        return httpx.Response(200)

    probes = tuple(settings.Probe(f"https://lms{n}.lumen.example.org/") for n in range(watch.PROBE_CONCURRENCY))
    config = settings.Config(sites={SITE: settings.Site(SITE, SITE, probes=probes)})
    before, watch.TRANSPORT = watch.TRANSPORT, httpx.MockTransport(slow)
    try:
        started = time.monotonic()
        found = asyncio.run(watch.probe_all([(PROJECT, config)]))
        assert time.monotonic() - started < 2 and len(found) == len(probes) and all(o.ok for o in found.values())
    finally:
        watch.TRANSPORT = before
    stuck = settings.Probe("https://lms.lumen.example.org/", timeout=1)

    async def never(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        return httpx.Response(200)

    async def one():
        async with httpx.AsyncClient(transport=httpx.MockTransport(never)) as client:
            return await watch.check(client, stuck)

    started = time.monotonic()
    outcome = asyncio.run(one())
    assert not outcome.ok and outcome.error == "TimeoutError" and time.monotonic() - started < 5


def test_ops_watch_runs_as_the_hubs_job_names_it(client, ops, hub_db, site):
    site.answers[HEALTH] = [500]
    params = {"projects": [PROJECT, "elsewhere"]}
    found = client.portal.call(lambda: watch.run(params, context(client, hub_db)))
    assert set(found["projects"]) == {PROJECT} and found["projects"][PROJECT]["changed"] == []
