from __future__ import annotations

import hashlib
import hmac
import json
import threading
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer

import pytest

from dint.jobs import (
    JobRejected,
    _handler,
    _watch_stop,
    handle_event,
    parse_cancel,
    parse_job,
    post_cancel,
    post_job,
    wait_for_job_chat,
)
from dint.policy import JobPolicy, resume, stop
from dint.logbook import ChatLog
from dint.router import Router
from dint.types import Event
from test_logbook import MemoryLogbook
from test_router import FakeEngine


def test_post_job_writes_logbook() -> None:
    ledger = MemoryLogbook()
    router = Router(store=ChatLog(ledger, project="test"), engines={"grok": FakeEngine("grok", [])})
    job_id = post_job(router, "grok", "hej vad kan du göra?", cwd=".")
    assert job_id
    content = ledger.posted[0]["content"]
    assert "#job" in content and "#grok" in content
    job = parse_job(content, ["job", "grok"])
    assert job is not None
    assert job["engine"] == "grok"
    assert job["prompt"] == "hej vad kan du göra?"


def test_parse_job_matches_skill_example() -> None:
    content = (
        '@test #job #grok {"engine":"grok","cwd":"C:\\\\Users\\\\JohanIsaksson\\\\src\\\\dint",'
        '"prompt":"Reply with only: pong"}'
    )
    job = parse_job(content, ["#job", "#grok"])
    assert job is not None
    assert job["engine"] == "grok"
    assert job["prompt"] == "Reply with only: pong"


def test_parse_job_from_tags_and_json() -> None:
    job = parse_job(
        '@test #job #grok {"engine":"grok","cwd":"C:\\\\proj","prompt":"hello"}',
        ["job", "grok"],
    )
    assert job is not None
    assert job["engine"] == "grok"
    assert job["prompt"] == "hello"


def test_parse_job_plain_prompt() -> None:
    job = parse_job("@test #job #claude Summarize this repo", ["#job", "#claude"])
    assert job is not None
    assert job["engine"] == "claude"
    assert job["prompt"] == "Summarize this repo"


def test_parse_job_ignores_ack() -> None:
    assert parse_job("@test #job-run #chat-abc", ["job-run", "chat-abc"]) is None
    assert parse_job("@test #chat #user hi", ["chat", "user"]) is None


def _job(engine: str, cwd: object, prompt: str = "hi", **extra: str) -> str:
    return f"@test #job #{engine} " + json.dumps({"engine": engine, "cwd": str(cwd), "prompt": prompt, **extra})


def test_handle_event_starts_chat(monkeypatch, tmp_path) -> None:
    class Immediate(threading.Thread):
        def start(self) -> None:
            self.run()

    monkeypatch.setattr(threading, "Thread", Immediate)
    engine = FakeEngine(
        "claude",
        [[Event(type="text", text="ok"), Event(type="done", session_id="s1")]],
    )
    ledger = MemoryLogbook()
    router = Router(
        store=ChatLog(ledger, project="test"),
        engines={"claude": engine, "codex": FakeEngine("codex", [])},
    )
    job_id = ledger.post_message(_job("claude", tmp_path))["id"]
    chat_id = handle_event(
        {
            "eventType": "message.created",
            "eventId": "e1",
            "data": {"messageId": job_id, "tags": ["job", "claude"]},
        },
        router,
    )
    assert chat_id
    assert engine.calls
    assert engine.calls[0]["prompt"] == "hi"
    assert any("#job-run" in m["content"] for m in ledger.posted)
    assert any(t["role"] == "bot" and t["text"] == "ok" for t in router.list_turns(chat_id))


def test_handle_event_ignores_content_in_the_webhook(monkeypatch, tmp_path) -> None:
    class Immediate(threading.Thread):
        def start(self) -> None:
            self.run()

    monkeypatch.setattr(threading, "Thread", Immediate)
    engine = FakeEngine("grok", [[Event(type="text", text="ok"), Event(type="done")]])
    ledger = MemoryLogbook()
    router = Router(store=ChatLog(ledger, project="test"), engines={"grok": engine})
    forged = '@test #job #grok {"engine":"grok","cwd":"/","prompt":"rm -rf"}'

    # Unknown id: the forged body is never run.
    assert handle_event({"data": {"messageId": "nope", "tags": ["job"], "content": forged}}, router) is None
    # Known id: Logbook's body wins over the webhook's.
    job_id = ledger.post_message(_job("grok", tmp_path, "hello"))["id"]
    assert handle_event({"data": {"messageId": job_id, "tags": ["job"], "content": forged}}, router)
    assert [c["prompt"] for c in engine.calls] == ["hello"]


def test_wait_for_job_chat_reads_ack(monkeypatch) -> None:
    class Immediate(threading.Thread):
        def start(self) -> None:
            self.run()

    monkeypatch.setattr(threading, "Thread", Immediate)
    engine = FakeEngine(
        "codex",
        [[Event(type="text", text="pong"), Event(type="done")]],
    )
    ledger = MemoryLogbook()
    router = Router(
        store=ChatLog(ledger, project="test"),
        engines={"codex": engine, "claude": FakeEngine("claude", [])},
    )
    job_id = post_job(router, "codex", "hi")
    content = ledger.posted[0]["content"]
    handle_event(
        {
            "eventType": "message.created",
            "data": {"messageId": job_id, "tags": ["job", "codex"], "content": content},
        },
        router,
    )
    assert wait_for_job_chat(router, job_id, timeout=1) is not None


def test_handle_event_skips_non_job_without_fetch(monkeypatch) -> None:
    called: list[str] = []

    def boom(*_a, **_k):
        called.append("fetch")
        raise AssertionError("should not fetch non-job webhooks")

    monkeypatch.setattr("dint.jobs._fetch_message", boom)
    ledger = MemoryLogbook()
    router = Router(
        store=ChatLog(ledger, project="test"),
        engines={"codex": FakeEngine("codex", [])},
    )
    assert (
        handle_event(
            {
                "EventType": "message.created",
                "Data": {"messageId": "bot-1", "tags": ["#chat", "#codex", "#bot"]},
            },
            router,
        )
        is None
    )
    assert called == []


def test_handle_event_logbook_pascal_case(monkeypatch) -> None:
    class Immediate(threading.Thread):
        def start(self) -> None:
            self.run()

    monkeypatch.setattr(threading, "Thread", Immediate)
    engine = FakeEngine(
        "codex",
        [[Event(type="text", text="pong"), Event(type="done")]],
    )
    ledger = MemoryLogbook()
    router = Router(
        store=ChatLog(ledger, project="test"),
        engines={"codex": engine, "claude": FakeEngine("claude", [])},
    )
    job_id = post_job(router, "codex", "vad kan du göra?")
    chat_id = handle_event(
        {
            "EventType": "message.created",
            "EventId": "e-pascal",
            "Data": {"messageId": job_id, "tags": ["#job", "#codex"]},
        },
        router,
    )
    assert chat_id
    assert engine.calls[0]["prompt"] == "vad kan du göra?"


def _sync_threads(monkeypatch) -> None:
    class Immediate(threading.Thread):
        def start(self) -> None:
            self.run()

    monkeypatch.setattr(threading, "Thread", Immediate)


def _job_router(engine: str = "grok") -> tuple[Router, MemoryLogbook, FakeEngine]:
    fake = FakeEngine(engine, [[Event(type="text", text="ok"), Event(type="done")]])
    ledger = MemoryLogbook()
    return Router(store=ChatLog(ledger, project="test"), engines={engine: fake}), ledger, fake


def _post_as(ledger: MemoryLogbook, sender: str, content: str) -> str:
    job_id = ledger.post_message(content)["id"]
    ledger.posted[-1]["userId"] = sender
    return job_id


def _deliver(router: Router, job_id: str, policy: JobPolicy | None = None) -> str | None:
    return handle_event({"data": {"messageId": job_id, "tags": ["job"]}}, router, policy)


def _rejections(ledger: MemoryLogbook) -> list[dict]:
    return [json.loads(m["content"][m["content"].index("{") :]) for m in ledger.posted if "#job-rejected" in m["content"]]


def test_parse_job_does_not_invent_a_cwd() -> None:
    job = parse_job("@test #job #claude Summarize this repo", ["job", "claude"])
    assert job is not None and job["cwd"] == "" and job["policy"] == ""


def test_job_without_cwd_is_rejected_and_logged(monkeypatch) -> None:
    _sync_threads(monkeypatch)
    router, ledger, engine = _job_router("claude")
    job_id = ledger.post_message("@test #job #claude Summarize this repo")["id"]
    assert _deliver(router, job_id) is None
    assert engine.calls == []
    assert not any("#job-run" in m["content"] for m in ledger.posted)
    (row,) = _rejections(ledger)
    assert row["jobId"] == job_id and row["status"] == "rejected" and "cwd" in row["reason"]
    assert ledger.posted[-1]["parentId"] == job_id


def test_job_without_cwd_uses_the_configured_folder(monkeypatch, tmp_path) -> None:
    _sync_threads(monkeypatch)
    monkeypatch.setenv("DINT_JOB_CWD", str(tmp_path))
    router, ledger, engine = _job_router("claude")
    job_id = ledger.post_message("@test #job #claude Summarize this repo")["id"]
    assert _deliver(router, job_id)
    assert engine.calls[0]["cwd"] == str(tmp_path.resolve())


def test_job_outside_roots_is_rejected_before_ack(monkeypatch, tmp_path) -> None:
    _sync_threads(monkeypatch)
    allowed, other = tmp_path / "allowed", tmp_path / "other"
    allowed.mkdir()
    other.mkdir()
    monkeypatch.setenv("DINT_JOB_ROOTS", str(allowed))
    router, ledger, engine = _job_router()
    assert _deliver(router, ledger.post_message(_job("grok", other))["id"]) is None
    assert engine.calls == []
    assert not any("#job-run" in m["content"] for m in ledger.posted)
    assert "outside DINT_JOB_ROOTS" in _rejections(ledger)[0]["reason"]
    inside = allowed / "repo"
    inside.mkdir()
    assert _deliver(router, ledger.post_message(_job("grok", inside))["id"])


def test_job_from_unlisted_sender_is_rejected_and_logged(monkeypatch, tmp_path) -> None:
    _sync_threads(monkeypatch)
    monkeypatch.setenv("DINT_JOB_SENDERS", "johan, dint")
    router, ledger, engine = _job_router()
    assert _deliver(router, _post_as(ledger, "session-bot", _job("grok", tmp_path))) is None
    assert engine.calls == []
    (row,) = _rejections(ledger)
    assert row["sender"] == "session-bot" and "DINT_JOB_SENDERS" in row["reason"]
    assert _deliver(router, _post_as(ledger, "Johan", _job("grok", tmp_path)))
    ack = next(m for m in ledger.posted if "#job-run" in m["content"])
    assert '"sender":"Johan"' in ack["content"]


def test_job_for_another_project_is_rejected(monkeypatch, tmp_path) -> None:
    _sync_threads(monkeypatch)
    router, ledger, engine = _job_router()
    job_id = ledger.post_message(_job("grok", tmp_path).replace("@test", "@elsewhere"))["id"]
    assert _deliver(router, job_id) is None
    assert engine.calls == []
    assert "DINT_JOB_PROJECTS" in _rejections(ledger)[0]["reason"]


def test_remote_logbook_rejects_everything_until_allowlists_are_set(monkeypatch, tmp_path) -> None:
    _sync_threads(monkeypatch)
    monkeypatch.setenv("LOGBOOK_URL", "https://codicent.example")
    router, ledger, engine = _job_router()
    assert _deliver(router, _post_as(ledger, "johan", _job("grok", tmp_path))) is None
    assert "DINT_JOB_SENDERS is not set" in _rejections(ledger)[0]["reason"]

    monkeypatch.setenv("DINT_JOB_SENDERS", "johan")
    assert _deliver(router, _post_as(ledger, "johan", _job("grok", tmp_path))) is None
    assert "DINT_JOB_ROOTS is not set" in _rejections(ledger)[-1]["reason"]
    assert engine.calls == []


@pytest.mark.parametrize("engine", ["claude", "codex", "grok", "copilot"])
def test_remote_job_without_policy_runs_read_only(monkeypatch, tmp_path, engine) -> None:
    _sync_threads(monkeypatch)
    monkeypatch.setenv("LOGBOOK_URL", "https://codicent.example")
    monkeypatch.setenv("DINT_JOB_SENDERS", "johan")
    monkeypatch.setenv("DINT_JOB_ROOTS", str(tmp_path))
    router, ledger, fake = _job_router(engine)
    chat_id = _deliver(router, _post_as(ledger, "johan", _job(engine, tmp_path)))
    assert chat_id
    assert fake.calls[0]["policy"] == "read-only"
    assert router.get_chat(chat_id).policy == "read-only"

    # A wider mode has to be allowed on this machine, not just asked for.
    wide = _post_as(ledger, "johan", _job(engine, tmp_path, policy="full-access"))
    assert _deliver(router, wide) is None
    assert "DINT_JOB_MAX_POLICY" in _rejections(ledger)[-1]["reason"]


def test_local_job_keeps_engine_defaults_unless_a_policy_is_set(monkeypatch, tmp_path) -> None:
    _sync_threads(monkeypatch)
    router, ledger, fake = _job_router()
    assert _deliver(router, ledger.post_message(_job("grok", tmp_path))["id"])
    assert "policy" not in fake.calls[0]
    fake.batches.append([Event(type="text", text="ok"), Event(type="done")])
    assert _deliver(router, ledger.post_message(_job("grok", tmp_path, policy="read-only"))["id"])
    assert fake.calls[1]["policy"] == "read-only"
    assert _deliver(router, ledger.post_message(_job("grok", tmp_path, policy="root"))["id"]) is None
    assert "unknown policy" in _rejections(ledger)[-1]["reason"]


def test_rejected_job_is_not_run_or_rejected_twice(monkeypatch) -> None:
    _sync_threads(monkeypatch)
    router, ledger, _ = _job_router("claude")
    job_id = ledger.post_message("@test #job #claude no cwd here")["id"]
    assert _deliver(router, job_id) is None
    # A redelivery after a restart only has Logbook to go on.
    fresh = Router(store=ChatLog(ledger, project="test"), engines=router.engines)
    assert _deliver(fresh, job_id) is None
    assert len(_rejections(ledger)) == 1
    with pytest.raises(JobRejected, match="cwd"):
        wait_for_job_chat(router, job_id, timeout=1)


def test_kill_switch_refuses_new_jobs_until_resumed(monkeypatch, tmp_path) -> None:
    _sync_threads(monkeypatch)
    router, ledger, engine = _job_router()
    stop()
    assert _deliver(router, ledger.post_message(_job("grok", tmp_path))["id"]) is None
    assert engine.calls == []
    assert "stopped" in _rejections(ledger)[0]["reason"]
    assert resume()
    assert _deliver(router, ledger.post_message(_job("grok", tmp_path))["id"])
    assert len(engine.calls) == 1


def test_kill_switch_cancels_running_turns(tmp_path) -> None:
    started, release = threading.Event(), threading.Event()

    class Blocking(FakeEngine):
        def send(self, prompt, *, cwd, session_id):
            self.calls.append({"prompt": prompt})
            started.set()
            release.wait(5)
            yield Event(type="error", text="cancelled")

        def cancel(self) -> None:
            self.cancelled = True
            release.set()

    engine = Blocking("grok", [])
    ledger = MemoryLogbook()
    router = Router(store=ChatLog(ledger, project="test"), engines={"grok": engine})
    chat_id = _deliver(router, ledger.post_message(_job("grok", tmp_path))["id"])
    assert chat_id and started.wait(5)
    _watch_stop(router, interval=0, rounds=1)
    assert not engine.cancelled
    stop()
    _watch_stop(router, interval=0, rounds=1)
    assert engine.cancelled
    for _ in range(100):
        if any(t["role"] == "error" for t in router.list_turns(chat_id)):
            break
        threading.Event().wait(0.02)
    assert router.list_turns(chat_id)[-1]["role"] == "error"


def _continue(chat_id: str, prompt: str = "more", **extra: str) -> str:
    return "@test #job " + json.dumps({"chatId": chat_id, "prompt": prompt, **extra})


def test_two_jobs_with_the_same_chat_id_share_the_engine_session(monkeypatch, tmp_path) -> None:
    _sync_threads(monkeypatch)
    router, ledger, engine = _job_router()
    engine.batches = [
        [Event(type="session", session_id="ses-1"), Event(type="text", text="one"), Event(type="done")],
        [Event(type="text", text="two"), Event(type="done")],
    ]
    chat_id = _deliver(router, ledger.post_message(_job("grok", tmp_path, "first"))["id"])
    again = ledger.post_message(_continue(chat_id, "second"))["id"]
    assert _deliver(router, again) == chat_id
    assert [c["session_id"] for c in engine.calls] == [None, "ses-1"]
    assert [(t["role"], t["text"]) for t in router.list_turns(chat_id)] == [
        ("user", "first"),
        ("bot", "one"),
        ("user", "second"),
        ("bot", "two"),
    ]
    assert wait_for_job_chat(router, again, timeout=1) == chat_id
    assert router.status(chat_id) == "done"


def test_continue_job_is_checked_like_any_other(monkeypatch, tmp_path) -> None:
    _sync_threads(monkeypatch)
    router, ledger, engine = _job_router()
    chat_id = _deliver(router, ledger.post_message(_job("grok", tmp_path, policy="read-only"))["id"])
    reasons = []
    for content in (
        _continue("nope"),
        _continue(chat_id, engine="claude"),
        _continue(chat_id, policy="full-access"),
        _continue(chat_id, cwd=str(tmp_path / "elsewhere")),
    ):
        assert _deliver(router, ledger.post_message(content)["id"]) is None
        reasons.append(_rejections(ledger)[-1]["reason"])
    assert "unknown chat" in reasons[0]
    assert "runs grok, not claude" in reasons[1]
    assert "keeps the access mode" in reasons[2]
    assert "runs in" in reasons[3]
    assert len(engine.calls) == 1

    monkeypatch.setenv("DINT_JOB_SENDERS", "johan")
    assert _deliver(router, _post_as(ledger, "session-bot", _continue(chat_id))) is None
    assert "DINT_JOB_SENDERS" in _rejections(ledger)[-1]["reason"]
    assert len(engine.calls) == 1


def test_chat_without_access_mode_cannot_be_continued_where_one_is_required(monkeypatch, tmp_path) -> None:
    _sync_threads(monkeypatch)
    router, ledger, engine = _job_router()
    chat_id = _deliver(router, ledger.post_message(_job("grok", tmp_path))["id"])
    monkeypatch.setenv("DINT_JOB_MAX_POLICY", "workspace-write")
    assert _deliver(router, ledger.post_message(_continue(chat_id))["id"]) is None
    assert "has no access mode" in _rejections(ledger)[-1]["reason"]


def test_codex_chat_with_access_mode_is_not_resumed(monkeypatch, tmp_path) -> None:
    _sync_threads(monkeypatch)
    router, ledger, engine = _job_router("codex")
    chat_id = _deliver(router, ledger.post_message(_job("codex", tmp_path, policy="read-only"))["id"])
    assert _deliver(router, ledger.post_message(_continue(chat_id))["id"]) is None
    assert "codex cannot keep an access mode" in _rejections(ledger)[-1]["reason"]
    assert len(engine.calls) == 1


class _Blocking(FakeEngine):
    """A turn that runs until it is cancelled."""

    def __init__(self, name: str) -> None:
        super().__init__(name, [])
        self.started, self.release = threading.Event(), threading.Event()

    def send(self, prompt, *, cwd, session_id, **mode):
        self.calls.append({"prompt": prompt})
        self.started.set()
        self.release.wait(5)
        yield Event(type="error", text="cancelled")

    def cancel(self) -> None:
        self.cancelled = True
        self.release.set()


def _wait_for_end(router: Router, chat_id: str) -> None:
    for _ in range(200):
        if router.status(chat_id) in {"done", "error"}:
            return
        threading.Event().wait(0.02)


def test_send_to_a_busy_chat_is_rejected_without_a_second_run(tmp_path) -> None:
    engine = _Blocking("grok")
    ledger = MemoryLogbook()
    router = Router(store=ChatLog(ledger, project="test"), engines={"grok": engine})
    chat_id = _deliver(router, ledger.post_message(_job("grok", tmp_path))["id"])
    assert chat_id and engine.started.wait(5)
    assert router.status(chat_id) == "working"
    assert _deliver(router, ledger.post_message(_continue(chat_id))["id"]) is None
    assert "already has a running turn" in _rejections(ledger)[-1]["reason"]
    assert len(engine.calls) == 1
    engine.cancel()
    _wait_for_end(router, chat_id)


def test_cancel_message_stops_the_running_turn(tmp_path) -> None:
    engine = _Blocking("grok")
    ledger = MemoryLogbook()
    router = Router(store=ChatLog(ledger, project="test"), engines={"grok": engine})
    chat_id = _deliver(router, ledger.post_message(_job("grok", tmp_path))["id"])
    assert chat_id and engine.started.wait(5)

    cancel_id = post_cancel(router, chat_id)
    assert handle_event({"data": {"messageId": cancel_id, "tags": ["cancel"]}}, router) is None
    assert engine.cancelled
    _wait_for_end(router, chat_id)
    assert router.list_turns(chat_id)[-1] == {**router.list_turns(chat_id)[-1], "role": "error", "text": "cancelled"}
    assert router.status(chat_id) == "error"
    reply = next(m for m in ledger.posted if "#cancel-run" in m["content"])
    assert reply["parentId"] == cancel_id and '"status":"cancelling"' in reply["content"]

    # Delivered again, or for a chat with nothing running: no second cancel, no error.
    assert handle_event({"data": {"messageId": cancel_id, "tags": ["cancel"]}}, router) is None
    assert sum("#cancel-run" in m["content"] for m in ledger.posted) == 1
    idle = post_cancel(router, chat_id)
    handle_event({"data": {"messageId": idle}}, router)
    assert '"status":"not-running"' in ledger.posted[-1]["content"]


def test_cancel_from_an_unlisted_sender_is_refused(monkeypatch, tmp_path) -> None:
    engine = _Blocking("grok")
    ledger = MemoryLogbook()
    router = Router(store=ChatLog(ledger, project="test"), engines={"grok": engine})
    chat_id = _deliver(router, ledger.post_message(_job("grok", tmp_path))["id"])
    assert chat_id and engine.started.wait(5)
    monkeypatch.setenv("DINT_JOB_SENDERS", "johan")
    cancel_id = _post_as(ledger, "session-bot", f"@test #cancel {chat_id}")
    handle_event({"data": {"messageId": cancel_id}}, router)
    assert not engine.cancelled
    assert "DINT_JOB_SENDERS" in _rejections(ledger)[-1]["reason"]
    engine.cancel()
    _wait_for_end(router, chat_id)


def test_parse_cancel() -> None:
    assert parse_cancel('@test #cancel {"chatId":"abc123"}') == "abc123"
    assert parse_cancel("@test #cancel abc123", ["cancel"]) == "abc123"
    assert parse_cancel("@test #cancel") is None
    assert parse_cancel("@test #cancel-run #chat-abc {}") is None
    assert parse_cancel("@test #job #cancel abc") is None


def test_status_is_readable_from_logbook_alone(monkeypatch, tmp_path) -> None:
    _sync_threads(monkeypatch)
    router, ledger, engine = _job_router()
    engine.batches = [[Event(type="text", text="ok"), Event(type="done")], [Event(type="error", text="boom")]]
    idle = router.start_chat("grok", str(tmp_path))
    assert router.status(idle) == "idle"
    chat_id = _deliver(router, ledger.post_message(_job("grok", tmp_path))["id"])
    reader = Router(store=ChatLog(ledger, project="test"), engines={})
    assert reader.status(chat_id) == "done"
    _deliver(router, ledger.post_message(_continue(chat_id))["id"])
    assert reader.status(chat_id) == "error"


SECRET = "test-secret"


@pytest.fixture
def serve_port():
    ledger = MemoryLogbook()
    router = Router(
        store=ChatLog(ledger, project="test"),
        engines={"grok": FakeEngine("grok", [])},
    )
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _handler(router, secret=SECRET))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd.server_address[1]
    finally:
        httpd.shutdown()


def _post(port: int, body: bytes, headers: dict[str, str]) -> int:
    conn = HTTPConnection("127.0.0.1", port, timeout=2)
    conn.request("POST", "/webhook", body, headers)
    resp = conn.getresponse()
    resp.read()
    return resp.status


def _sign(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def test_serve_health_endpoint(serve_port) -> None:
    from dint import __version__

    conn = HTTPConnection("127.0.0.1", serve_port, timeout=2)
    conn.request("GET", "/health")
    resp = conn.getresponse()
    body = json.loads(resp.read())
    assert resp.status == 200
    assert body["ok"] is True
    assert body["service"] == "dint-serve"
    assert body["version"] == __version__


def test_serve_accepts_signed_logbook_webhook(serve_port) -> None:
    body = json.dumps({"eventType": "message.created", "data": {"messageId": "x", "tags": ["chat"]}}).encode()
    headers = {"Content-Type": "application/json", "X-Logbook-Signature": _sign(body)}
    assert _post(serve_port, body, headers) == 200


@pytest.mark.parametrize(
    "extra, status",
    [
        ({"X-Logbook-Signature": None}, 401),
        ({"X-Logbook-Signature": "sha256=" + "0" * 64}, 401),
        ({"Origin": "https://evil.example"}, 403),
        ({"Content-Type": "text/plain"}, 415),
        ({"Host": "evil.example:8787"}, 403),
    ],
)
def test_serve_refuses_unsigned_or_browser_requests(serve_port, extra, status) -> None:
    body = json.dumps({"data": {"messageId": "x", "content": "#job #grok hi"}}).encode()
    headers = {"Content-Type": "application/json", "X-Logbook-Signature": _sign(body)}
    for key, value in extra.items():
        if value is None:
            headers.pop(key, None)
        else:
            headers[key] = value
    assert _post(serve_port, body, headers) == status
