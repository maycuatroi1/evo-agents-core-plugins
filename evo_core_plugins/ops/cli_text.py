"""The words of ``evo-agents hub ops`` without ``--json``: the routes answer them for the query ``render=text``, and
the CLI prints them as they are. Standard library only."""

from __future__ import annotations

INDENT = "  "


def table(header: tuple[str, ...], rows: list[tuple]) -> list[str]:
    widths = [max(len(str(cell)) for cell in column) for column in zip(header, *rows, strict=False)]
    return [("  ".join(str(c).ljust(w) for c, w in zip(row, widths, strict=True))).rstrip() for row in (header, *rows)]


def _when(value: str | None) -> str:
    return "-" if not value else value[:16].replace("T", " ")


def _what(found: dict) -> str:
    name = found["alertname"] + (f" ({found['service']})" if found["service"] else "")
    return f"{found['site']}: {name}"


def incidents(found: list[dict]) -> str:
    if not found:
        return "No incident."
    rows = [
        (item["ref"], item["state"], item["severity"], _what(item), item["instance"] or "-", _when(item["opened_at"]))
        for item in found
    ]
    return "\n".join(table(("ref", "state", "severity", "what", "instance", "opened"), rows))


def incident(found: dict) -> str:
    lines = [f"{found['ref']}  [{found['state']}]  {found['severity']}  {_what(found)}"]
    facts = [
        ("instance", found["instance"]),
        ("summary", found["summary"]),
        ("opened", _when(found["opened_at"])),
        ("resolved", _when(found["resolved_at"]) if found["resolved_at"] else None),
        ("acknowledged by", found["acknowledged_by"]),
        ("agent runs", ", ".join(str(run) for run in found["agent_runs"])),
    ]
    lines += [f"{name}: {value}" for name, value in facts if value]
    firing = [alert for alert in found["alerts"] if alert["status"] == "firing"]
    lines.append(f"Alerts: {len(firing)} firing of {len(found['alerts'])}")
    if found["timeline"]:
        lines.append("Timeline:")
        for event in found["timeline"]:
            state = f" -> {event['state']}" if event["state"] else ""
            lines.append(f"{INDENT}{_when(event['at'])}  {event['kind']}{state}  {event['actor']}  {event['body']}")
    return "\n".join(lines)


def _age(seconds: int | None) -> str:
    if seconds is None:
        return "never"
    if seconds < 120:
        return f"{seconds}s"
    return f"{seconds // 60}m"


def sites(found: list[dict]) -> str:
    if not found:
        return "No site in the config of plugin ops."
    rows = []
    for site in found:
        probes = [probe for probe in site["probes"] if probe["ok"] is False]
        probed = f"{len(site['probes']) - len(probes)}/{len(site['probes'])} ok" if site["probes"] else "-"
        beat = _age(site["heartbeat_age_seconds"]) + (" SILENT" if site["silent"] else "")
        rows.append((site["code"], beat, probed, ", ".join(site["open_incidents"]) or "-"))
    return "\n".join(table(("site", "heartbeat", "probes", "open"), rows))


def token(found: dict) -> str:
    lines = [f"Token of site {found['site']}: {found['token']}"]
    if found["url"]:
        lines.append(f"Webhook: {found['url']}")
    return "\n".join(lines)


__all__ = ["incident", "incidents", "sites", "token"]
