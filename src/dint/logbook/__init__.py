"""Chat ledger on Codicent Logbook.

Matches Codicent-core conversations:
  - header is the root (no parentId)
  - each turn posts with parentId = previous message
  - #user vs #bot tags
  - get_history (GetMessageHistory) walks the ParentId / OriginalMessageId chain
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any

from dint.logbook.mcp import McpLogbook
from dint.logbook.rest import LogbookError, RestLogbook
from dint.types import Chat, Logbook, Role

CHAT_ROLES = {"header", "session", "user", "bot", "tool", "error"}
HEADER_TAG = "chat-header"
PAGE = 100
TURN_ROLES = {"user", "bot", "tool", "error"}


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def default_logbook() -> Logbook:
    url = _env("LOGBOOK_URL", "http://127.0.0.1:5100")
    key = _env("LOGBOOK_API_KEY", "")
    if _env("LOGBOOK_TRANSPORT", "rest") == "mcp":
        return McpLogbook(url, key)
    return RestLogbook(url, key)


class ChatLog:
    """One header per chat; turns are children via parentId."""

    def __init__(self, logbook: Logbook | None = None, *, project: str | None = None) -> None:
        self.logbook = logbook or default_logbook()
        self.project = project or _env("LOGBOOK_PROJECT", "dint")

    def post(self, chat: Chat, role: Role, text: str = "") -> str:
        tags = ["chat", chat.engine, f"chat-{chat.chat_id}"]
        if role == "session":
            text = text or (chat.external_session_id or "")
        elif role == "header":
            tags.append(HEADER_TAG)
        else:
            tags.extend(["turn", role])
        payload = {
            "chatId": chat.chat_id,
            "engine": chat.engine,
            "role": role,
            "cwd": chat.cwd,
            "externalSessionId": chat.external_session_id,
            "text": text,
            "ts": _now(),
        }
        if chat.policy:
            payload["policy"] = chat.policy
        msg_id = _id(
            self.logbook.post_message(
                format_content(self.project, tags, payload),
                parent_id=chat.tail_id,
            )
        )
        chat.tail_id = msg_id or chat.tail_id
        if role == "header":
            chat.header_id = msg_id
        return msg_id

    def get_chat(self, chat_id: str) -> Chat | None:
        rows = self.list_messages(chat_id)
        if not rows:
            return None
        header = next((r for r in rows if r.get("role") == "header"), rows[0])
        session = None
        for r in rows:
            if r.get("externalSessionId"):
                session = r["externalSessionId"]
        return Chat(
            chat_id=header["chatId"],
            engine=header["engine"],
            cwd=header["cwd"],
            external_session_id=session,
            header_id=header.get("id"),
            tail_id=rows[-1].get("id"),
            policy=header.get("policy") or None,
        )

    def list_messages(self, chat_id: str) -> list[dict[str, Any]]:
        # GetMessageHistory can truncate content; #chat-<id> search keeps the full body.
        tagged = [
            r
            for r in (_record(item) for item in self._all(f"#chat-{chat_id}"))
            if r and r.get("chatId") == chat_id and r.get("role") in CHAT_ROLES
        ]
        by_id: dict[str, dict[str, Any]] = {}
        header_id = next((r.get("id") for r in tagged if r.get("role") == "header" and r.get("id")), None)
        if header_id:
            for rec in (_record(item) for item in self.logbook.get_history(header_id)):
                if rec and rec.get("id") and rec.get("role") in CHAT_ROLES:
                    by_id[str(rec["id"])] = rec
        for rec in tagged:
            rid = rec.get("id")
            by_id[str(rid) if rid else f"anon-{len(by_id)}"] = rec
        return _in_chain_order(list(by_id.values()))

    def _all(self, search: str) -> list[dict[str, Any]]:
        return _all_pages(self.logbook, search)

    def list_turns(self, chat_id: str) -> list[dict[str, Any]]:
        return [r for r in self.list_messages(chat_id) if r.get("role") in TURN_ROLES]

    def list_chats(self, *, length: int = PAGE) -> list[dict[str, Any]]:
        """Every chat, newest activity first.

        Headers carry their own tag, so all chats are found however many turns there
        are. Engine session, latest timestamp and preview come from the `length` most
        recent rows; a chat that has been quiet for longer shows its header only.
        Chats started before headers were tagged are listed while they are recent.
        """
        headers = [_record(item) for item in self._all(f"#{HEADER_TAG}")]
        recent = [_record(item) for item in self.logbook.get_messages("#chat", length=length)]
        chats: dict[str, dict[str, Any]] = {}
        for rec in [*headers, *recent]:
            if not rec or not rec.get("chatId"):
                continue
            cid = str(rec["chatId"])
            cur = chats.setdefault(
                cid,
                {
                    "chatId": cid,
                    "engine": rec.get("engine") or "",
                    "cwd": rec.get("cwd") or "",
                    "externalSessionId": None,
                    "ts": "",
                    "preview": "",
                    "headerId": None,
                },
            )
            if rec.get("engine"):
                cur["engine"] = rec["engine"]
            if rec.get("cwd"):
                cur["cwd"] = rec["cwd"]
            if rec.get("externalSessionId"):
                cur["externalSessionId"] = rec["externalSessionId"]
            if rec.get("role") == "header":
                cur["headerId"] = rec.get("id")
            ts = rec.get("ts") or ""
            if ts >= (cur.get("ts") or ""):
                cur["ts"] = ts
                preview = rec.get("text") or rec.get("role") or ""
                if preview:
                    cur["preview"] = preview
        return sorted(chats.values(), key=lambda c: c.get("ts") or "", reverse=True)


def _in_chain_order(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rows in the order they were posted.

    Every row's parentId is the row before it, so the chain is the order. Timestamps
    only break ties: between rows whose parent is missing, and between two rows that
    were posted onto the same parent.
    """

    def when(r: dict[str, Any]) -> tuple[str, str]:
        return str(r.get("ts") or ""), str(r.get("id") or "")

    ids = {str(r.get("id")) for r in rows if r.get("id")}
    children: dict[str, list[dict[str, Any]]] = {}
    roots: list[dict[str, Any]] = []
    for r in rows:
        parent = str(r.get("parentId") or "")
        if parent and parent in ids and parent != str(r.get("id") or ""):
            children.setdefault(parent, []).append(r)
        else:
            roots.append(r)
    ordered: list[dict[str, Any]] = []
    done: set[int] = set()
    stack = sorted(roots, key=when, reverse=True)
    while stack:
        r = stack.pop()
        if id(r) in done:
            continue
        done.add(id(r))
        ordered.append(r)
        stack.extend(sorted(children.get(str(r.get("id") or ""), []), key=when, reverse=True))
    # A parentId cycle would leave rows unreached; keep them rather than drop them.
    ordered.extend(sorted((r for r in rows if id(r) not in done), key=when))
    return ordered


def _all_pages(logbook: Logbook, search: str, *, page: int = PAGE) -> list[dict[str, Any]]:
    """Every message matching search, not just the first page."""
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    start = 0
    while True:
        batch = logbook.get_messages(search, start=start, length=page)
        fresh = [m for m in batch if _item_id(m) not in seen]
        seen.update(_item_id(m) for m in fresh)
        rows.extend(fresh)
        # A short page is the last one; a page with nothing new means paging is not honored.
        if len(batch) < page or not fresh:
            return rows
        start += page


def _item_id(item: dict[str, Any]) -> str:
    return str(item.get("id") or item.get("Id") or id(item))


def _record(item: dict[str, Any]) -> dict[str, Any] | None:
    content = item.get("content") or item.get("Content") or ""
    payload = extract_json(str(content))
    if not payload:
        return None
    payload["id"] = str(item.get("id") or item.get("Id") or payload.get("id") or "")
    parent = item.get("parentId") or item.get("ParentId")
    if parent:
        payload["parentId"] = str(parent)
    return payload


def _id(result: dict[str, Any]) -> str:
    return str(result.get("id") or result.get("Id") or "")


def format_content(project: str, tags: list[str], payload: dict[str, Any]) -> str:
    parts: list[str] = []
    if project:
        parts.append("@" + project.lstrip("@"))
    seen: set[str] = set()
    for tag in tags:
        t = tag.strip().lstrip("#")
        if t and t not in seen:
            seen.add(t)
            parts.append("#" + t)
    parts.append(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    return " ".join(parts)


def extract_json(content: str) -> dict[str, Any] | None:
    i = content.find("{")
    if i < 0:
        return None
    try:
        # raw_decode stops at the end of the object, so text after it does not matter.
        data, _ = json.JSONDecoder().raw_decode(content[i:])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _now() -> str:
    # Milliseconds: rows are ordered by ts, and a turn posts several within one second.
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


__all__ = [
    "ChatLog",
    "LogbookError",
    "McpLogbook",
    "RestLogbook",
    "default_logbook",
    "extract_json",
    "format_content",
]
