"""A member's evo-pet relay as the hub calls it: the source token in a Bearer header, never in a log line or an error,
and the relay's refusals as the errors the hub's deliveries know."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from evo_agents.hub.server import core_plugin_api as hub

KIND = "evo-pet"
CLEARED = hub.Clearance("customer", "domestic-only", below=True)
CALL_TIMEOUT_SECONDS = 10.0
DEFAULT_RETRY_SECONDS = 5.0
MAX_RELAY_URL_CHARS = 300
MAX_ERROR_CHARS = 300
SIGNATURE_PREFIX = "sha256="
LOOPBACK_HOSTS = ("localhost",)

TRANSPORT: httpx.AsyncBaseTransport | None = None


def plugin() -> hub.Plugin:
    return hub.plugin(__name__)


class RelayError(Exception):
    def __init__(self, status: int, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


def relay_url(value: str) -> str | None:
    if not isinstance(value, str) or len(value) > MAX_RELAY_URL_CHARS:
        return None
    try:
        parts = urlsplit(value.strip())
        host = parts.hostname
        _ = parts.port
    except ValueError:
        return None
    if not host or parts.username or parts.password or parts.query or parts.fragment:
        return None
    if parts.scheme == "http" and not _loopback(host):
        return None
    if parts.scheme not in ("http", "https"):
        return None
    return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}"


def _loopback(host: str) -> bool:
    if host in LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def signature(secret: str, timestamp: str, body: bytes) -> str:
    digest = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return SIGNATURE_PREFIX + digest


def signed(secret: str, timestamp: str, body: bytes, given: str) -> bool:
    return hmac.compare_digest(signature(secret, timestamp, body).encode(), given.encode())


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return max(1.0, float(response.headers.get("retry-after", "")))
    except ValueError:
        return None


def _said(response: httpx.Response) -> str:
    try:
        found = response.json()
    except ValueError:
        found = None
    if isinstance(found, dict) and isinstance(found.get("message"), str):
        return found["message"][:MAX_ERROR_CHARS]
    return response.reason_phrase or "no reason given"


@dataclass(frozen=True)
class Relay:
    url: str
    token: str

    @classmethod
    def of(cls, config: Any) -> Relay | None:
        url, token = config.get("relay_url"), config.get("token")
        if not isinstance(url, str) or not isinstance(token, str) or relay_url(url) != url or not token:
            return None
        return cls(url, token)

    async def call(self, method: str, path: str, body: dict | None = None) -> dict:
        headers = {"Authorization": f"Bearer {self.token}"}
        try:
            async with httpx.AsyncClient(transport=TRANSPORT, timeout=CALL_TIMEOUT_SECONDS) as client:
                response = await client.request(method, self.url + path, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise RelayError(0, f"the evo-pet relay could not be reached ({type(exc).__name__})") from None
        if response.is_success:
            try:
                found = response.json()
            except ValueError:
                return {}
            return found if isinstance(found, dict) else {}
        message = f"the evo-pet relay answered {response.status_code}: {_said(response)}"
        raise RelayError(response.status_code, message, _retry_after(response))


def channel_error(exc: RelayError) -> Exception:
    if exc.status == 429:
        return hub.RetryAfter(exc.retry_after or DEFAULT_RETRY_SECONDS, str(exc))
    if exc.status in (401, 403):
        return hub.ChannelGone(f"{exc}: the relay no longer takes the hub's token, so link the evo-pet again")
    if 400 <= exc.status < 500 and exc.status not in (408, 425):
        return hub.Undeliverable(str(exc))
    return exc
