from __future__ import annotations

import json

from dint.logbook import ChatLog, extract_json, format_content
from dint.types import Chat


class MemoryLogbook:
    def __init__(self) -> None:
        self.posted: list[dict] = []

    def post_message(self, message: str, parent_id: str | None = None) -> dict:
        msg_id = f"m{len(self.posted) + 1}"
        self.posted.append({"id": msg_id, "content": message, "parentId": parent_id})
        return {"id": msg_id}

    def get_message(self, message_id: str) -> dict | None:
        for m in self.posted:
            if m["id"] == message_id:
                return m
        return None

    def get_messages(self, search: str | None = None, *, start: int = 0, length: int = 100) -> list[dict]:
        items = list(self.posted)
        if search:
            items = [m for m in items if search in m["content"]]
        return items[start : start + length]

    def get_history(self, message_id: str) -> list[dict]:
        by_id = {m["id"]: m for m in self.posted}
        root = message_id
        seen: set[str] = set()
        while root in by_id and by_id[root].get("parentId") and root not in seen:
            seen.add(root)
            root = by_id[root]["parentId"]
        out: list[dict] = []
        for m in self.posted:
            cur = m["id"]
            hops = 0
            while cur and hops < 50:
                if cur == root:
                    out.append(m)
                    break
                cur = (by_id.get(cur) or {}).get("parentId")
                hops += 1
        return out


def test_format_content_uses_flat_tags_and_json() -> None:
    content = format_content(
        "dint",
        ["chat", "turn", "claude", "user", "chat-abc"],
        {
            "chatId": "abc",
            "engine": "claude",
            "role": "user",
            "cwd": r"C:\proj",
            "externalSessionId": "ses-1",
            "text": "hello",
            "ts": "2026-08-20T16:42:00Z",
        },
    )
    assert content.startswith("@dint #chat #turn #claude #user #chat-abc ")
    payload = json.loads(content[content.index("{") :])
    assert payload["externalSessionId"] == "ses-1"


def test_parent_id_chains_user_and_bot() -> None:
    ledger = MemoryLogbook()
    store = ChatLog(ledger, project="dint")
    chat = Chat(chat_id="abc123abc123", engine="claude", cwd=r"C:\proj")
    header_id = store.post(chat, "header")
    chat.external_session_id = "ses-1"
    store.post(chat, "session")
    user_id = store.post(chat, "user", "hi")
    bot_id = store.post(chat, "bot", "hello")

    assert header_id == "m1"
    assert ledger.posted[0]["parentId"] is None
    assert ledger.posted[1]["parentId"] == header_id
    assert ledger.posted[2]["parentId"] == "m2"
    assert ledger.posted[3]["parentId"] == user_id
    assert "#user" in ledger.posted[2]["content"]
    assert "#bot" in ledger.posted[3]["content"]
    assert "#turn" not in ledger.posted[0]["content"]

    loaded = store.get_chat("abc123abc123")
    assert loaded is not None
    assert loaded.external_session_id == "ses-1"
    assert loaded.header_id == header_id
    assert loaded.tail_id == bot_id
    hist = store.list_messages("abc123abc123")
    assert [r["role"] for r in hist] == ["header", "session", "user", "bot"]
    assert [r.get("parentId") for r in hist] == [None, header_id, "m2", user_id]
    turns = store.list_turns("abc123abc123")
    assert [t["role"] for t in turns] == ["user", "bot"]
    assert turns[0]["text"] == "hi"


def test_list_messages_keeps_bot_when_history_truncates() -> None:
    class Truncating(MemoryLogbook):
        def get_history(self, message_id: str) -> list[dict]:
            rows = super().get_history(message_id)
            out = []
            for m in rows:
                content = m["content"]
                if len(content) > 280:
                    out.append({**m, "content": content[:280] + "..."})
                else:
                    out.append(m)
            return out

    ledger = Truncating()
    store = ChatLog(ledger, project="dint")
    chat = Chat(chat_id="67c78a6be9e3", engine="codex", cwd=r"C:\proj")
    store.post(chat, "header")
    store.post(chat, "user", "vad kan du göra?")
    chat.external_session_id = "ses-1"
    store.post(chat, "session")
    answer = (
        "Jag kan fungera som din tekniska partner och faktiskt utföra arbete, inte bara ge råd. "
        + ("x" * 400)
    )
    store.post(chat, "bot", answer)
    ledger.post_message(
        '@dint #job-run #codex #chat-67c78a6be9e3 {"chatId":"67c78a6be9e3","jobId":"job-1"}'
    )

    hist = store.list_messages("67c78a6be9e3")
    assert [r["role"] for r in hist] == ["header", "user", "session", "bot"]
    bot = hist[-1]
    assert bot["text"] == answer
    assert bot["text"].startswith("Jag kan fungera")


def test_list_chats_groups_headers() -> None:
    ledger = MemoryLogbook()
    store = ChatLog(ledger, project="dint")
    a = Chat(chat_id="aaa111aaa111", engine="claude", cwd=r"C:\a")
    b = Chat(chat_id="bbb222bbb222", engine="codex", cwd=r"C:\b")
    store.post(a, "header")
    store.post(a, "user", "first")
    store.post(b, "header")
    store.post(b, "user", "second")
    chats = store.list_chats()
    ids = [c["chatId"] for c in chats]
    assert "aaa111aaa111" in ids
    assert "bbb222bbb222" in ids
    by_id = {c["chatId"]: c for c in chats}
    assert by_id["aaa111aaa111"]["engine"] == "claude"
    assert by_id["bbb222bbb222"]["preview"] == "second"


def test_long_chat_lists_every_turn() -> None:
    ledger = MemoryLogbook()
    log = ChatLog(ledger, project="dint")
    chat = Chat("long", "claude", "/proj")
    log.post(chat, "header")
    for i in range(130):
        log.post(chat, "user", f"q{i}")
        log.post(chat, "bot", f"a{i}")
    turns = log.list_turns("long")
    assert len(turns) == 260
    assert [t["text"] for t in turns[:2]] == ["q0", "a0"]
    assert turns[-1]["text"] == "a129"
    assert log.get_chat("long").tail_id == ledger.posted[-1]["id"]


def test_list_chats_finds_chats_buried_under_newer_turns() -> None:
    ledger = MemoryLogbook()
    log = ChatLog(ledger, project="dint")
    for i in range(120):
        log.post(Chat(f"c{i:03d}", "grok", f"/proj/{i}"), "header")
    busy = Chat("busy", "claude", "/busy")
    log.post(busy, "header")
    for i in range(150):
        log.post(busy, "user", f"q{i}")
    chats = {c["chatId"]: c for c in log.list_chats()}
    assert len(chats) == 121
    assert chats["c000"]["cwd"] == "/proj/0" and chats["c000"]["engine"] == "grok"


def test_paging_stops_when_the_logbook_ignores_start() -> None:
    class NoPaging(MemoryLogbook):
        def get_messages(self, search=None, *, start=0, length=100):
            return super().get_messages(search, start=0, length=length)

    ledger = NoPaging()
    log = ChatLog(ledger, project="dint")
    chat = Chat("np", "claude", "/proj")
    log.post(chat, "header")
    for i in range(150):
        log.post(chat, "user", f"q{i}")
    assert len(log.list_turns("np")) == 99


def test_extract_json_ignores_text_after_the_object() -> None:
    assert extract_json('@dint #job {"prompt":"hi {x}","n":1} thanks!\n-- sent from phone') == {
        "prompt": "hi {x}",
        "n": 1,
    }
    assert extract_json("no json here") is None
    assert extract_json("@dint {broken") is None
