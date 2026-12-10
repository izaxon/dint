from __future__ import annotations

import uuid
from collections.abc import Iterator

from dint.engines import default_engines
from dint.logbook import ChatLog
from dint.types import Chat, Engine, Event

ENGINES = {"claude", "codex", "grok", "copilot"}


class Router:
    """Fan-out: Engine CLIs do the work, ChatLog is the ledger."""

    def __init__(
        self,
        store: ChatLog | None = None,
        engines: dict[str, Engine] | None = None,
    ) -> None:
        self.store = store or ChatLog()
        self.engines = engines or default_engines()
        self._chats: dict[str, Chat] = {}
        self._active: dict[str, Engine] = {}

    def start_chat(self, engine: str, cwd: str, *, policy: str | None = None) -> str:
        engine = engine.strip().lower()
        if engine not in ENGINES:
            raise ValueError(f"unknown engine: {engine}")
        chat = Chat(uuid.uuid4().hex[:12], engine, cwd, policy=policy)
        self.store.post(chat, "header")
        self._chats[chat.chat_id] = chat
        return chat.chat_id

    def send(self, chat_id: str, prompt: str, *, timeout: float | None = None) -> Iterator[Event]:
        if chat_id in self._active:
            raise RuntimeError(f"chat {chat_id} already has a running turn")
        chat = self._load(chat_id)
        engine = self._engine_for(chat.engine)
        self.store.post(chat, "user", prompt)
        self._active[chat_id] = engine
        assistant: list[str] = []
        errors: list[str] = []
        completed = False
        try:
            # Only chats with an access mode pass it on, so engines without one still work.
            mode: dict = {"policy": chat.policy} if chat.policy else {}
            if timeout:
                mode["timeout"] = timeout
            for event in engine.send(
                prompt, cwd=chat.cwd, session_id=chat.external_session_id, **mode
            ):
                if event.session_id and event.session_id != chat.external_session_id:
                    chat.external_session_id = event.session_id
                    self._chats[chat_id] = chat
                    # Also when an engine hands out a new id mid-chat: the next turn,
                    # possibly in another process, resumes from what Logbook says.
                    self.store.post(chat, "session")
                if event.type == "text" and event.text:
                    assistant.append(event.text)
                elif event.type == "tool":
                    self.store.post(chat, "tool", event.text or event.tool or "tool")
                elif event.type == "error":
                    text = event.text or "error"
                    if text not in errors:
                        errors.append(text)
                yield event
            completed = True
        finally:
            self._active.pop(chat_id, None)
            text = "".join(assistant).strip()
            if text:
                self.store.post(chat, "bot", text)
            if not errors and not text:
                # Every turn ends in a bot or error row, so readers can tell it is over.
                errors.append("no reply" if completed else "interrupted")
            if errors:
                self.store.post(chat, "error", "\n".join(errors))

    def cancel(self, chat_id: str) -> None:
        engine = self._active.get(chat_id)
        if engine is not None:
            engine.cancel()
        else:
            self._load(chat_id)

    def cancel_all(self) -> int:
        """Stop every turn running in this process. Returns how many were told to stop."""
        engines = list(self._active.values())
        for engine in engines:
            engine.cancel()
        return len(engines)

    def status(self, chat_id: str) -> str:
        """idle, working, done or error, read from the chat's rows alone.

        Every turn ends in a bot or error row, so a user row with nothing after it
        is a turn still running (or one whose process died before it could say so).
        """
        state = "idle"
        for turn in self.list_turns(chat_id):
            role = turn.get("role")
            if role == "user":
                state = "working"
            elif role == "bot" and state != "error":
                state = "done"
            elif role == "error":
                state = "error"
        return state

    def list_turns(self, chat_id: str) -> list[dict]:
        return self.store.list_turns(chat_id)

    def get_chat(self, chat_id: str) -> Chat:
        return self._load(chat_id)

    def list_chats(self) -> list[dict]:
        return self.store.list_chats()

    def _engine_for(self, name: str) -> Engine:
        proto = self.engines[name]
        cls = type(proto)
        binary = getattr(proto, "binary", None)
        if binary is not None:
            try:
                return cls(binary=binary)
            except TypeError:
                pass
        return proto

    def _load(self, chat_id: str) -> Chat:
        chat = self.store.get_chat(chat_id) or self._chats.get(chat_id)
        if chat is None:
            raise KeyError(f"unknown chat: {chat_id}")
        self._chats[chat_id] = chat
        return chat
