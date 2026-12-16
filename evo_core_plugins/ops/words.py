"""The words ops shows people in notices, mail and the timeline, in Vietnamese."""

from __future__ import annotations

from datetime import UTC, datetime

LEVEL = {"critical": "Nghiêm trọng", "warning": "Cảnh báo", "none": "Thông tin"}
OVER = "Đã hết"
HEADLINE = {
    "opened": "Sự cố mới",
    "escalated": "Tăng mức",
    "reopened": "Mở lại",
    "resolved": OVER,
    "reminder": "Nhắc lại: chưa ai nhận",
}
STATE = {"open": "Đang mở", "acknowledged": "Đã nhận", "mitigated": "Đã giảm nhẹ", "resolved": OVER}


def level(severity: str) -> str:
    return LEVEL.get(severity, severity)


def what(site: str, alertname: str, service: str) -> str:
    return f"{site}: {alertname}" + (f" ({service})" if service else "")


def subject(change: str, severity: str, site: str, alertname: str, service: str) -> str:
    tag = OVER if change == "resolved" else level(severity)
    head = f"[{tag}] {what(site, alertname, service)}"
    return f"{HEADLINE['reminder']}: {head}" if change == "reminder" else head


def moment(value: datetime | None) -> str:
    if value is None:
        return "-"
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


__all__ = ["HEADLINE", "LEVEL", "OVER", "STATE", "level", "moment", "subject", "what"]
