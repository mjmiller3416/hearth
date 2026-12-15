"""Synthetic Gmail API messages (format=full) in the shapes real shipping senders use."""

from __future__ import annotations

import base64
import datetime as dt
import itertools
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_ids = itertools.count(1)
ET = dt.timezone(dt.timedelta(hours=-5))  # December in the household zone


def b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode().rstrip("=")


def at(text: str) -> dt.datetime:
    """'2026-12-14 09:00' in the household zone (EST in December) as an aware datetime."""
    return dt.datetime.fromisoformat(text).replace(tzinfo=ET)


def message(
    subject: str,
    body: str = "",
    *,
    sender: str = "Cozy Socks Co <store@cozysocks.com>",
    html: str | None = None,
    when: str = "2026-12-14 09:00",
    labels: tuple[str, ...] = ("INBOX", "CATEGORY_UPDATES"),
    to: str = "Family <family@example.net>",
    headers: dict[str, str] | None = None,
    msg_id: str | None = None,
    thread_id: str | None = None,
) -> dict:
    """One Gmail message. `body` is the text/plain part; `html` adds a text/html part."""
    mid = msg_id or f"m{next(_ids):05d}"
    head = [{"name": "From", "value": sender}, {"name": "To", "value": to}, {"name": "Subject", "value": subject}]
    for name, value in (headers or {}).items():
        head.append({"name": name, "value": value})
    parts = []
    if body:
        parts.append({"mimeType": "text/plain", "headers": [{"name": "Content-Type", "value": 'text/plain; charset="UTF-8"'}], "body": {"data": b64(body)}})
    if html is not None:
        parts.append({"mimeType": "text/html", "headers": [{"name": "Content-Type", "value": "text/html; charset=utf-8"}], "body": {"data": b64(html)}})
    return {
        "id": mid,
        "threadId": thread_id or "t" + mid,
        "labelIds": list(labels),
        "internalDate": str(int(at(when).timestamp() * 1000)),
        "payload": {"mimeType": "multipart/alternative", "headers": head, "parts": parts},
    }


class FakeGmail:
    """Stands in for gmail.Gmail: serves the given messages, newest first, and counts reads."""

    def __init__(self, messages: list[dict], failing: set[str] | None = None) -> None:
        self.messages = {m["id"]: m for m in messages}
        self.reads: list[str] = []
        self.queries: list[str] = []
        self.failing = failing or set()

    def list_messages(self, query: str, cap: int = 400) -> list[dict]:
        self.queries.append(query)
        ordered = sorted(self.messages.values(), key=lambda m: int(m["internalDate"]), reverse=True)
        return [{"id": m["id"], "threadId": m["threadId"]} for m in ordered][:cap]

    def message(self, msg_id: str) -> dict:
        import gmail

        self.reads.append(msg_id)
        if msg_id in self.failing:
            raise gmail.GmailError("Gmail read failed", 500)
        return self.messages[msg_id]
