"""The config of the core plugin ops and what it reads from it: the sites that send alerts, the webhook's secret, the
Mailgun account that mails the operators, and whether the on-call agent takes new incidents."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncConnection

from evo_agents.hub.server import core_plugin_api as hub

log = logging.getLogger(__name__)

PLUGIN = "ops"
SITE_CODE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
EMAIL = r"^[^@\s]+@[^@\s]+$"
DEFAULT_HEARTBEAT_MINUTES = 5
DEFAULT_PROBE_TIMEOUT_SECONDS = 10
MAX_PROBE_TIMEOUT_SECONDS = 30
DEFAULT_MAILGUN_BASE_URL = "https://api.mailgun.net"

SECRET = {"type": "string", "x-secret": True}
_EMAILS = {"type": "array", "items": {"type": "string", "pattern": EMAIL, "maxLength": 254}, "maxItems": 50}

CONFIG = {
    "type": "object",
    "properties": {
        "webhook_secret": {
            "title": "Webhook secret",
            "description": "The key each site's token is derived from: HMAC-SHA256 of '<project>:<site>'. Unset, the "
            "webhook answers 404 to every site.",
            **SECRET,
        },
        "sites": {
            "title": "Sites",
            "description": "The stacks that send alerts, each by its code: who else gets its mail, how long its "
            "Watchdog may stay silent, and the URLs the hub checks itself.",
            "type": "array",
            "maxItems": 100,
            "items": {
                "type": "object",
                "required": ["code"],
                "properties": {
                    "code": {"type": "string", "pattern": SITE_CODE.pattern},
                    "title": {"type": "string", "maxLength": 200},
                    "emails": _EMAILS,
                    "heartbeat_minutes": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 1440,
                        "default": DEFAULT_HEARTBEAT_MINUTES,
                    },
                    "probes": {
                        "type": "array",
                        "maxItems": 20,
                        "items": {
                            "type": "object",
                            "required": ["url"],
                            "properties": {
                                "url": {"type": "string", "pattern": "^https?://", "maxLength": 2048},
                                "status": {"type": "integer", "minimum": 100, "maximum": 599, "default": 200},
                                "timeout": {
                                    "type": "number",
                                    "minimum": 1,
                                    "maximum": MAX_PROBE_TIMEOUT_SECONDS,
                                    "default": DEFAULT_PROBE_TIMEOUT_SECONDS,
                                },
                            },
                        },
                    },
                },
            },
            "default": [],
        },
        "mailgun_api_key": {
            "title": "Mailgun API key",
            "description": "The private key of the Mailgun account.",
            **SECRET,
        },
        "mailgun_domain": {
            "title": "Mailgun domain",
            "description": "The sending domain mail goes out of.",
            "type": "string",
        },
        "mailgun_base_url": {
            "title": "Mailgun API base URL",
            "description": "https://api.mailgun.net, or https://api.eu.mailgun.net for an account in the EU.",
            "type": "string",
            "pattern": "^https://",
            "default": DEFAULT_MAILGUN_BASE_URL,
        },
        "mail_from": {
            "title": "Mail from",
            "description": "The sender of incident mail, such as 'Ops <ops@mg.example.org>'; ops@<domain> when unset.",
            "type": "string",
            "maxLength": 300,
        },
        "mail_to": {
            "title": "Mail to",
            "description": "Who gets the mail of every site's incidents, besides each site's own emails.",
            **_EMAILS,
            "default": [],
        },
        "auto_agent": {
            "title": "Hand new incidents to the on-call agent",
            "description": "A new critical incident is handed once to the agent type oncall, when the project "
            "enabled it.",
            "type": "boolean",
            "default": True,
        },
        "auto_warning": {
            "title": "Hand warnings too",
            "description": "With the on-call agent on, a new warning incident is handed to it as well.",
            "type": "boolean",
            "default": False,
        },
    },
}


@dataclass(frozen=True)
class Probe:
    url: str
    status: int = 200
    timeout: float = DEFAULT_PROBE_TIMEOUT_SECONDS


@dataclass(frozen=True)
class Site:
    code: str
    title: str
    emails: tuple[str, ...] = ()
    heartbeat_minutes: int = DEFAULT_HEARTBEAT_MINUTES
    probes: tuple[Probe, ...] = ()


@dataclass(frozen=True)
class Config:
    secret: str = field(default="", repr=False)
    sites: Mapping[str, Site] = field(default_factory=dict)
    mailgun_api_key: str = field(default="", repr=False)
    mailgun_domain: str = ""
    mailgun_base_url: str = DEFAULT_MAILGUN_BASE_URL
    mail_from: str = ""
    mail_to: tuple[str, ...] = ()
    auto_agent: bool = True
    auto_warning: bool = False

    @property
    def mails(self) -> bool:
        return bool(self.mailgun_api_key and self.mailgun_domain)

    @property
    def sender(self) -> str:
        return self.mail_from or f"ops@{self.mailgun_domain}"

    def recipients(self, site: str) -> list[str]:
        found = self.sites.get(site)
        return list(dict.fromkeys([*self.mail_to, *(found.emails if found else ())]))


def handle() -> hub.Plugin:
    return hub.plugin(__name__)


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _int(value, default: int, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return default
    return min(max(int(value), low), high)


def _emails(values) -> tuple[str, ...]:
    if not isinstance(values, list | tuple):
        return ()
    return tuple(
        dict.fromkeys(item.strip() for item in values if isinstance(item, str) and re.match(EMAIL, item.strip()))
    )


def _probe(value) -> Probe | None:
    if not isinstance(value, Mapping):
        return None
    url = _text(value.get("url"))
    if not url.startswith(("http://", "https://")):
        return None
    timeout = value.get("timeout")
    seconds = float(timeout) if isinstance(timeout, int | float) and not isinstance(timeout, bool) else None
    return Probe(
        url,
        _int(value.get("status"), 200, 100, 599),
        min(max(seconds or DEFAULT_PROBE_TIMEOUT_SECONDS, 1.0), MAX_PROBE_TIMEOUT_SECONDS),
    )


def _site(value) -> Site | None:
    if not isinstance(value, Mapping):
        return None
    code = _text(value.get("code"))
    if not SITE_CODE.match(code):
        return None
    given = value.get("probes")
    probes = [_probe(item) for item in given] if isinstance(given, list) else []
    return Site(
        code,
        _text(value.get("title")) or code,
        _emails(value.get("emails")),
        _int(value.get("heartbeat_minutes"), DEFAULT_HEARTBEAT_MINUTES, 1, 1440),
        tuple(dict.fromkeys(probe for probe in probes if probe is not None)),
    )


def parse(values: Mapping) -> Config:
    sites: dict[str, Site] = {}
    for item in values.get("sites") or []:
        found = _site(item)
        if found is None:
            log.warning("ops left out a site its config cannot use", extra={"given": str(item)[:200]})
        elif found.code not in sites:
            sites[found.code] = found
    base = _text(values.get("mailgun_base_url")) or DEFAULT_MAILGUN_BASE_URL
    return Config(
        secret=_text(values.get("webhook_secret")),
        sites=sites,
        mailgun_api_key=_text(values.get("mailgun_api_key")),
        mailgun_domain=_text(values.get("mailgun_domain")),
        mailgun_base_url=base.rstrip("/"),
        mail_from=_text(values.get("mail_from")),
        mail_to=_emails(values.get("mail_to")),
        auto_agent=values.get("auto_agent") is not False,
        auto_warning=values.get("auto_warning") is True,
    )


async def config(conn: AsyncConnection, project: str, hub_config) -> Config:
    found = await hub.plugin_config(conn, handle(), hub_config, project=project)
    return parse(found.values)


__all__ = ["CONFIG", "Config", "PLUGIN", "Probe", "Site", "config", "handle", "parse"]
