from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field

import httpx

from evo_core_plugins.evo_pet import relay

RELAY_URL = "https://pet.test"
SOURCE_ID = "src-hub-1"
TOKEN = "evs_fake_source_token_0001"
SECRET = "fake-webhook-secret-0001"
SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")
NOTE_KEYS = frozenset(
    {"kind", "key", "title", "body", "source", "link", "urgent", "due", "options", "recommended", "reply", "steps"}
)
MESSAGE_KEYS = frozenset({"id", "chat", "from", "name", "text", "sent_at"})
CLOSE_REASONS = frozenset({"answered_elsewhere", "expired", "cancelled", "closed"})


@dataclass
class FakeRelay:
    sources: dict = field(default_factory=lambda: {TOKEN: SOURCE_ID})
    notes: dict = field(default_factory=dict)
    closed: dict = field(default_factory=dict)
    messages: list = field(default_factory=list)
    calls: list = field(default_factory=list)
    inbound_url: str | None = None
    failures: list = field(default_factory=list)

    def fail_next(self, status: int, retry_after: int | None = None) -> None:
        self.failures.append((status, retry_after))

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        path = request.url.path
        self.calls.append((request.method, path, body))
        assert str(request.url).startswith(RELAY_URL)
        given = request.headers.get("authorization", "").removeprefix("Bearer ")
        source = self.sources.get(given)
        if source is None:
            return _error(401, "unauthorized", "no such token")
        if self.failures:
            status, retry_after = self.failures.pop(0)
            headers = {"retry-after": str(retry_after)} if retry_after else {}
            return httpx.Response(status, json={"error": "failed", "message": "made to fail"}, headers=headers)
        if (request.method, path) == ("GET", "/v1/source"):
            return httpx.Response(200, json={"id": source, "kind": "hub", "name": "hub", "created_at": "now"})
        if (request.method, path) == ("PATCH", "/v1/source"):
            self.inbound_url = body["inbound_url"]
            return httpx.Response(200, json={"id": source, "inbound_url": self.inbound_url})
        if (request.method, path) == ("POST", "/v1/notes"):
            return self._note(body)
        found = re.fullmatch(r"/v1/notes/(.+)/close", path)
        if request.method == "POST" and found:
            key = found.group(1)
            if key not in self.notes:
                return _error(404, "not_found", f"no note {key}")
            assert body["reason"] in CLOSE_REASONS and set(body) <= {"reason", "text"}
            assert "text" not in body or 1 <= len(body["text"]) <= 500
            self.closed[key] = body
            return httpx.Response(200, json={"key": key, "state": "closed"})
        if (request.method, path) == ("POST", "/v1/messages"):
            assert set(body) <= MESSAGE_KEYS and body["from"] == "source"
            assert SLUG.fullmatch(body["id"]) and SLUG.fullmatch(body["chat"])
            assert 1 <= len(body["text"]) <= 8000 and 1 <= len(body.get("name", "x")) <= 80
            self.messages.append(body)
            return httpx.Response(201, json={"seq": len(self.messages), "message": body})
        return _error(404, "not_found", path)

    def _note(self, note: dict) -> httpx.Response:
        assert set(note) <= NOTE_KEYS and {"kind", "key", "title"} <= set(note)
        assert note["kind"] in ("decide", "do", "fyi") and SLUG.fullmatch(note["key"])
        assert 1 <= len(note["title"]) <= 200 and 1 <= len(note.get("source", "x")) <= 80
        if note["kind"] == "decide":
            assert 1 <= len(note["options"]) <= 8
            assert all(SLUG.fullmatch(item["id"]) and 1 <= len(item["label"]) <= 80 for item in note["options"])
        if "recommended" in note:
            assert note["recommended"] in [item["id"] for item in note["options"]]
        if "link" in note:
            assert re.match(r"https?://", note["link"])
        created = note["key"] not in self.notes
        self.notes[note["key"]] = note
        return httpx.Response(201 if created else 200, json=note)


def _error(status: int, error: str, message: str) -> httpx.Response:
    return httpx.Response(status, json={"error": error, "message": message})


def signed_headers(event: str, body: bytes, secret: str = SECRET, at: int | None = None) -> dict:
    timestamp = str(int(time.time()) if at is None else at)
    return {
        "content-type": "application/json",
        "x-evo-pet-event": event,
        "x-evo-pet-delivery": "dlv-1",
        "x-evo-pet-timestamp": timestamp,
        "x-evo-pet-signature": relay.signature(secret, timestamp, body),
    }
