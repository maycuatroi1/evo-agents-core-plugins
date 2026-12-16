"""Incident mail through the Mailgun HTTP API: one message to the operators of a site, whose words name only the
alert, its level, site, machine, service, summary, times and the ticket's link."""

from __future__ import annotations

from datetime import datetime
from urllib.parse import quote

import httpx
from sqlalchemy.engine import Row

from evo_core_plugins.ops import incidents, words
from evo_core_plugins.ops.settings import Config

TRANSPORT: httpx.AsyncBaseTransport | None = None
TIMEOUT_SECONDS = 10.0


class MailError(Exception):
    pass


def text_of(row: Row, change: str, url: str | None, now: datetime) -> str:
    lines = [
        words.HEADLINE[change],
        "",
        f"Mã: {incidents.ref(row.number)}",
        f"Cảnh báo: {row.alertname}",
        f"Mức: {words.level(row.severity)}",
        f"Site: {row.site}",
        f"Máy: {row.instance or '-'}",
        f"Dịch vụ: {row.service or '-'}",
        f"Tóm tắt: {row.summary or '-'}",
        f"Bắt đầu: {words.moment(row.opened_at)}",
    ]
    if row.resolved_at is not None:
        lines.append(f"Kết thúc: {words.moment(row.resolved_at)}")
    lines.append(f"Lúc gửi: {words.moment(now)}")
    if url:
        lines += ["", f"Xem: {url}"]
    return "\n".join(lines) + "\n"


async def send(config: Config, to: list[str], subject: str, text: str) -> None:
    url = f"{config.mailgun_base_url}/v3/{quote(config.mailgun_domain, safe='')}/messages"
    form = {"from": config.sender, "to": ", ".join(to), "subject": subject, "text": text}
    try:
        async with httpx.AsyncClient(transport=TRANSPORT, timeout=TIMEOUT_SECONDS) as client:
            answer = await client.post(url, data=form, auth=("api", config.mailgun_api_key))
    except httpx.HTTPError as exc:
        raise MailError(f"Mailgun did not answer: {type(exc).__name__}") from None
    if answer.status_code >= 300:
        raise MailError(f"Mailgun answered {answer.status_code}")


__all__ = ["MailError", "TRANSPORT", "send", "text_of"]
