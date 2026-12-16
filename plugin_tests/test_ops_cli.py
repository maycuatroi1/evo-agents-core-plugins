from __future__ import annotations

import secrets
from types import SimpleNamespace

import pytest

from evo_agents.hub.contract import commands
from evo_core_plugins.ops import hooks
from tests.hub import live, pg
from tests.hub.contract_keys import assert_json_keys
from tests.hub.test_run_cli import as_json, ok, write_credentials
from tests.hub.test_secrets_cli import run_cli

if pg.DSN:
    import httpx

PROJECT = "evo-agents"
SECRET = "northwind-hook-secret-0123456789"
CONFIG = {"webhook_secret": SECRET, "sites": [{"code": "lumen", "title": "Lumen College"}], "auto_agent": False}
VERBS = ("incidents", "show", "ack", "note", "resolve", "sites", "site-token")
SUMMARY = {
    "ref",
    "site",
    "alertname",
    "service",
    "instance",
    "severity",
    "state",
    "summary",
    "opened_at",
    "updated_at",
    "resolved_at",
    "acknowledged_at",
    "acknowledged_by",
    "agent_runs",
}
needs_pg = pytest.mark.skipif(not pg.DSN, reason=pg.SKIP_REASON)


def test_hub_ops_cli_commands_are_in_the_contract():
    printed = commands()
    assert {f"hub ops {verb}" for verb in VERBS} <= set(printed)
    listed = printed["hub ops incidents"]["json"]
    assert (listed["kind"], listed["schema"], set(listed["keys"])) == ("array", "OpsIncidentSummary", SUMMARY)
    for verb in ("show", "ack", "note", "resolve"):
        shown = printed[f"hub ops {verb}"]["json"]
        assert (shown["kind"], shown["schema"]) == ("object", "OpsIncident")
        assert set(shown["keys"]) == SUMMARY | {"alerts", "timeline", "link"}
    assert printed["hub ops sites"]["json"]["schema"] == "OpsSite"
    assert set(printed["hub ops site-token"]["json"]["keys"]) == {"site", "token", "url"}
    for verb in VERBS:
        options = {o["flags"][0]: o for o in printed[f"hub ops {verb}"]["options"]}
        assert "--json" in options and options["--project"]["required"]
    options = {o["flags"][0]: o for o in printed["hub ops incidents"]["options"]}
    assert {"--site", "--all", "--state"} <= set(options)
    noted = {o["flags"][0]: o for o in printed["hub ops note"]["options"]}
    assert noted["--state"]["choices"] == ["acknowledged", "mitigated", "resolved"] and "--needs-human" in noted


@pytest.fixture
def hub(hub_db, tmp_path, github):
    from evo_agents.hub.server.app import create_app
    from tests.hub.test_chats import OPEN_SINKS
    from tests.hub.test_plans import registration
    from tests.hub.test_run_stream import serving

    app = create_app(live.hub_config(hub_db, tmp_path, github, secrets_key=secrets.token_bytes(32)))
    with serving(app) as url, httpx.Client(base_url=url, timeout=10) as client:
        admin = live.bearer(live.sign_in(client, github, live.ADMIN, 302)["token"])
        assert client.put(f"/v1/projects/{PROJECT}", json=registration(OPEN_SINKS), headers=admin).status_code == 200
        homes, headers = {}, {}
        for login, github_id, role in (("owner", 601, "admin"), ("alice", 602, "writer"), ("eve", 605, "reader")):
            token = live.sign_in(client, github, login, github_id)["token"]
            grant = {"role": role, "max_level": "internal"}
            granted = client.put(f"/v1/admin/projects/{PROJECT}/grants/{login}", json=grant, headers=admin)
            assert granted.status_code == 200, granted.text
            homes[login], headers[login] = write_credentials(tmp_path / login, url, login, token), live.bearer(token)
        owner = headers["owner"]
        enabled = client.post(f"/v1/projects/{PROJECT}/plugins/ops/enable", json={"permissions": []}, headers=owner)
        assert enabled.status_code == 200, enabled.text
        written = client.post(f"/v1/projects/{PROJECT}/plugins/ops/config", json={"values": CONFIG}, headers=owner)
        assert written.status_code == 200, written.text
        yield SimpleNamespace(url=url, homes=homes, client=client)


def ops(hub, monkeypatch, capsys, who: str, *args: str):
    return run_cli(monkeypatch, capsys, hub.homes[who], "hub", "ops", *args, "--project", PROJECT)


def fire(hub, status: str = "firing") -> None:
    alert = {
        "status": status,
        "labels": {"alertname": "EvoDiskFull", "severity": "critical", "service": "django-web", "instance": "web-1"},
        "annotations": {"summary": "Disk / is 93% full"},
        "fingerprint": "f1",
    }
    body = {"version": "4", "status": status, "groupKey": "g", "alerts": [alert]}
    headers = {"Authorization": f"Bearer {hooks.site_token(SECRET, PROJECT, 'lumen')}"}
    answer = hub.client.post(f"/v1/hooks/ops/{PROJECT}/alertmanager/lumen", json=body, headers=headers)
    assert answer.status_code == 202, answer.text


@needs_pg
def test_hub_ops_cli_lists_shows_acknowledges_notes_and_resolves(hub, monkeypatch, capsys):
    assert as_json(ops(hub, monkeypatch, capsys, "eve", "incidents", "--json")) == []
    assert "No incident." in ok(ops(hub, monkeypatch, capsys, "eve", "incidents")).out
    fire(hub)
    listed = as_json(ops(hub, monkeypatch, capsys, "eve", "incidents", "--site", "lumen", "--json"))
    assert_json_keys("hub ops incidents", listed)
    assert [(i["ref"], i["state"], i["agent_runs"]) for i in listed] == [("OPS-1", "open", [])]
    assert (
        "OPS-1  open   critical  lumen: EvoDiskFull (django-web)"
        in ok(ops(hub, monkeypatch, capsys, "eve", "incidents")).out
    )
    shown = as_json(ops(hub, monkeypatch, capsys, "eve", "show", "OPS-1", "--json"))
    assert_json_keys("hub ops show", shown)
    assert "Timeline:" in ok(ops(hub, monkeypatch, capsys, "eve", "show", "ops-1")).out
    refused = ops(hub, monkeypatch, capsys, "eve", "ack", "OPS-1")
    assert refused.code == 1 and "writer" in refused.err
    acked = as_json(ops(hub, monkeypatch, capsys, "alice", "ack", "OPS-1", "--note", "on it", "--json"))
    assert_json_keys("hub ops ack", acked)
    assert (acked["state"], acked["acknowledged_by"]) == ("acknowledged", "alice")
    noted = as_json(
        ops(
            hub,
            monkeypatch,
            capsys,
            "alice",
            "note",
            "OPS-1",
            "journalctl --vacuum-size=1G",
            "--state",
            "mitigated",
            "--json",
        )
    )
    assert_json_keys("hub ops note", noted)
    assert noted["state"] == "mitigated" and noted["timeline"][-1]["body"] == "journalctl --vacuum-size=1G"
    closed = as_json(ops(hub, monkeypatch, capsys, "alice", "resolve", "OPS-1", "freed 4 GB", "--json"))
    assert_json_keys("hub ops resolve", closed)
    assert closed["state"] == "resolved"
    assert as_json(ops(hub, monkeypatch, capsys, "eve", "incidents", "--json")) == []
    every = as_json(ops(hub, monkeypatch, capsys, "eve", "incidents", "--all", "--json"))
    assert [i["ref"] for i in every] == ["OPS-1"]


@needs_pg
def test_hub_ops_cli_shows_the_sites_and_gives_an_admin_the_token(hub, monkeypatch, capsys):
    fire(hub)
    found = as_json(ops(hub, monkeypatch, capsys, "eve", "sites", "--json"))
    assert_json_keys("hub ops sites", found)
    assert [(s["code"], s["open_incidents"], s["heartbeat_at"]) for s in found] == [("lumen", ["OPS-1"], None)]
    assert "lumen" in ok(ops(hub, monkeypatch, capsys, "eve", "sites")).out
    given = as_json(ops(hub, monkeypatch, capsys, "owner", "site-token", "lumen", "--json"))
    assert_json_keys("hub ops site-token", given)
    assert given["token"] == hooks.site_token(SECRET, PROJECT, "lumen") and given["site"] == "lumen"
    assert given["token"] in ok(ops(hub, monkeypatch, capsys, "owner", "site-token", "lumen")).out
    refused = ops(hub, monkeypatch, capsys, "alice", "site-token", "lumen")
    assert refused.code == 1 and given["token"] not in refused.out + refused.err
    missing = ops(hub, monkeypatch, capsys, "owner", "site-token", "northwind")
    assert missing.code == 1 and "northwind" in missing.err
