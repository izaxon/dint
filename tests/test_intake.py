from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

from dint import intake as intake_mod
from dint.intake import CodicentClient, Intake, Poller
from dint.logbook import ChatLog
from dint.logbook.mcp import McpLogbook
from dint.logbook.rest import LogbookError
from dint.policy import JobPolicy, stop
from dint.router import Router
from dint.types import Event
from test_logbook import MemoryLogbook
from test_router import FakeEngine

TOKENS = {"johans-token": "johan", "strangers-token": "mallory"}


class FakeCodicent:
    """The slice of a Codicent server dint talks to, with its feed rules.

    Search is a text match, results are newest first, and a message that has a
    child is replaced by that child in the feed.
    """

    def __init__(self) -> None:
        self.rows: list[dict] = []
        self.requests: list[str] = []
        self.agents: set[str] = set()
        self.fail_posts = False
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                pass

            def _user(self) -> str | None:
                return TOKENS.get(self.headers.get("Authorization", "").removeprefix("Bearer "))

            def _send(self, status: int, body: object) -> None:
                data = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:  # noqa: N802
                url = urlparse(self.path)
                query = {k: v[0] for k, v in parse_qs(url.query).items()}
                owner.requests.append(self.path)
                owner.agents.add(self.headers.get("User-Agent", ""))
                if self._user() is None:
                    return self._send(401, {"error": "unauthorized"})
                if url.path == "/app/GetChatMessages":
                    parents = {r["parentId"] for r in owner.rows if r["parentId"]}
                    rows = [
                        r
                        for r in reversed(owner.rows)
                        if r["project"] == query["project"]
                        and r["id"] not in parents
                        and query.get("search", "") in r["content"]
                    ]
                    start, length = int(query.get("start", 0)), int(query.get("length", 100))
                    return self._send(200, [owner.public(r) for r in rows[start : start + length]])
                if url.path == "/app/GetChildMessages":
                    rows = [r for r in owner.rows if r["parentId"] == query["messageId"]]
                    return self._send(200, [owner.public(r) for r in rows])
                self._send(404, {})

            def do_POST(self) -> None:  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
                user = self._user()
                if user is None:
                    return self._send(401, {"error": "unauthorized"})
                if owner.fail_posts:
                    return self._send(500, {"error": "boom"})
                if urlparse(self.path).path != "/app/AddChatMessage":
                    return self._send(404, {})
                row = owner.add(user, body["content"], parent_id=body.get("parentId"))
                self._send(200, {"id": row["id"]})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def add(self, user: str, content: str, *, parent_id: str | None = None, age: float = 0) -> dict:
        project = next((t[1:] for t in content.split() if t.startswith("@")), "")
        created = datetime.now(timezone.utc) - timedelta(seconds=age)
        row = {
            "id": f"c{len(self.rows) + 1}",
            "nickname": user,
            "content": content,
            "project": project,
            "parentId": parent_id,
            # Seven fractional digits and no zone, as .NET writes a UTC DateTime.
            "createdAt": created.strftime("%Y-%m-%dT%H:%M:%S.%f") + "0",
        }
        self.rows.append(row)
        return row

    @staticmethod
    def public(row: dict) -> dict:
        return {k: v for k, v in row.items() if k != "project"} | {"tags": None, "type": "info"}

    def replies(self, tag: str) -> list[dict]:
        return [
            {**json.loads(r["content"][r["content"].index("{") :]), "_row": r}
            for r in self.rows
            if f"#{tag}" in r["content"].split()
        ]

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def codicent():
    server = FakeCodicent()
    yield server
    server.close()


@pytest.fixture
def sync_threads(monkeypatch):
    """Job turns run inline, so a poll has finished its jobs when it returns."""

    class JobsInline(threading.Thread):
        def start(self) -> None:
            if self.name.startswith("dint-job-"):
                self.run()
            else:
                super().start()

    monkeypatch.setattr(threading, "Thread", JobsInline)


def _setup(codicent: FakeCodicent, tmp_path, *, batches: int = 1, **policy: object):
    fake = FakeEngine("claude", [[Event(type="text", text="pong"), Event(type="done")] for _ in range(batches)])
    ledger = MemoryLogbook()
    router = Router(store=ChatLog(ledger, project="local"), engines={"claude": fake})
    channel = Intake(
        CodicentClient(codicent.url, "johans-token", "jobs"), "jobs", url=codicent.url, max_age=900
    )
    rules = JobPolicy(
        remote=True,
        projects=frozenset({"jobs"}),
        senders=frozenset({"johan"}),
        roots=(str(tmp_path),),
        default_policy="read-only",
        max_policy="read-only",
        **policy,
    )
    poller = Poller(channel, router, rules, state_path=tmp_path / "state" / "intake.json")
    return poller, router, ledger, fake


def _job(cwd: object, prompt: str = "ping", **extra: object) -> str:
    return "@jobs #job " + json.dumps({"engine": "claude", "cwd": str(cwd), "prompt": prompt, **extra})


def test_job_posted_after_start_runs_and_reports_back(codicent, tmp_path, sync_threads) -> None:
    poller, router, ledger, fake = _setup(codicent, tmp_path)
    assert poller.poll_once() == 0  # first round only takes note of what is there
    job = codicent.add("johan", _job(tmp_path))

    assert poller.poll_once() == 1

    assert fake.calls == [{"prompt": "ping", "cwd": str(tmp_path), "session_id": None, "policy": "read-only"}]
    (ack,) = codicent.replies("job-run")
    assert ack["jobId"] == job["id"] and ack["sender"] == "johan" and ack["policy"] == "read-only"
    assert ack["_row"]["parentId"] == job["id"]
    (done,) = codicent.replies("job-done")
    assert done["status"] == "done" and done["text"] == "pong" and done["chatId"] == ack["chatId"]
    assert done["_row"]["parentId"] == ack["_row"]["id"]
    # The chat itself is in the local ledger, not on the server.
    assert [t["role"] for t in router.list_turns(ack["chatId"])] == ["user", "bot"]
    assert not any("#chat-" in r["content"] or "#claude" in r["content"] for r in codicent.rows)
    assert not any("#job" in m["content"] for m in ledger.posted)


def test_history_from_before_the_first_start_is_not_run(codicent, tmp_path, sync_threads) -> None:
    codicent.add("johan", _job(tmp_path, "old one"))
    poller, _, _, fake = _setup(codicent, tmp_path)
    poller.poll_once()
    poller.poll_once()
    assert fake.calls == []
    assert codicent.replies("job-run") == [] and codicent.replies("job-rejected") == []


def test_job_runs_once_across_polls_and_restarts(codicent, tmp_path, sync_threads) -> None:
    poller, router, _, fake = _setup(codicent, tmp_path)
    poller.poll_once()
    codicent.add("johan", _job(tmp_path))
    poller.poll_once()
    poller.poll_once()
    restarted = Poller(poller.intake, router, poller.policy, state_path=poller.state_path)
    assert restarted.primed
    restarted.poll_once()
    assert len(fake.calls) == 1
    assert len(codicent.replies("job-run")) == 1


def test_job_posted_while_dint_was_down_runs_after_restart(codicent, tmp_path, sync_threads) -> None:
    poller, router, _, fake = _setup(codicent, tmp_path)
    poller.poll_once()
    codicent.add("johan", _job(tmp_path), age=60)
    restarted = Poller(poller.intake, router, poller.policy, state_path=poller.state_path)
    assert restarted.poll_once() == 1
    assert len(fake.calls) == 1


def test_stale_job_is_rejected_not_run(codicent, tmp_path, sync_threads) -> None:
    poller, _, _, fake = _setup(codicent, tmp_path)
    poller.poll_once()
    job = codicent.add("johan", _job(tmp_path), age=3600)
    poller.poll_once()
    poller.poll_once()
    assert fake.calls == []
    (rejection,) = codicent.replies("job-rejected")
    assert rejection["jobId"] == job["id"] and "DINT_INTAKE_MAX_AGE" in rejection["reason"]


def test_lost_state_file_does_not_rerun_an_answered_job(codicent, tmp_path, sync_threads) -> None:
    poller, router, _, fake = _setup(codicent, tmp_path, batches=2)
    poller.poll_once()
    job = codicent.add("johan", _job(tmp_path))
    poller.poll_once()
    # Same row offered again to a poller that remembers nothing: the server-side reply stops it.
    amnesiac = Poller(poller.intake, router, poller.policy, state_path=tmp_path / "other.json")
    amnesiac.primed = True
    amnesiac.intake.logbook.get_messages = lambda *a, **k: [  # type: ignore[method-assign]
        {**FakeCodicent.public(job), "userId": "johan"}
    ]
    amnesiac.poll_once()
    assert len(fake.calls) == 1


def test_stranger_and_wrong_folder_are_rejected_on_the_server(codicent, tmp_path, sync_threads) -> None:
    poller, _, _, fake = _setup(codicent, tmp_path)
    poller.poll_once()
    codicent.add("mallory", _job(tmp_path))
    codicent.add("johan", _job(tmp_path.parent))
    codicent.add("johan", _job(tmp_path, policy="full-access"))
    poller.poll_once()
    assert fake.calls == []
    reasons = sorted(r["reason"] for r in codicent.replies("job-rejected"))
    assert len(reasons) == 3
    assert any("mallory is not in DINT_JOB_SENDERS" in r for r in reasons)
    assert any("outside DINT_JOB_ROOTS" in r for r in reasons)
    assert any("above DINT_JOB_MAX_POLICY" in r for r in reasons)


def test_job_for_another_project_in_the_feed_is_rejected(codicent, tmp_path, sync_threads) -> None:
    # A token that drifted to another project returns that project's rows.
    poller, _, _, fake = _setup(codicent, tmp_path)
    poller.poll_once()
    row = codicent.add("johan", _job(tmp_path).replace("@jobs", "@other"))
    row["project"] = "jobs"
    poller.poll_once()
    assert fake.calls == []
    assert "project other" in codicent.replies("job-rejected")[0]["reason"]


def test_failed_turn_is_reported_as_job_failed(codicent, tmp_path, sync_threads) -> None:
    poller, router, _, _ = _setup(codicent, tmp_path)
    router.engines["claude"].batches = [[Event(type="error", text="claude exited 1: not logged in")]]
    poller.poll_once()
    codicent.add("johan", _job(tmp_path))
    poller.poll_once()
    (failed,) = codicent.replies("job-failed")
    assert failed["status"] == "failed" and "not logged in" in failed["error"]
    assert codicent.replies("job-done") == []


def test_long_reply_is_clipped_in_the_report(codicent, tmp_path, sync_threads) -> None:
    poller, router, _, _ = _setup(codicent, tmp_path)
    router.engines["claude"].batches = [[Event(type="text", text="x" * 9000), Event(type="done")]]
    poller.poll_once()
    codicent.add("johan", _job(tmp_path))
    poller.poll_once()
    (done,) = codicent.replies("job-done")
    assert done["truncated"] is True and len(done["text"]) == 4001


def test_follow_up_and_cancel_from_the_server(codicent, tmp_path, sync_threads) -> None:
    poller, router, _, fake = _setup(codicent, tmp_path, batches=2)
    poller.poll_once()
    codicent.add("johan", _job(tmp_path))
    poller.poll_once()
    chat_id = codicent.replies("job-run")[0]["chatId"]

    codicent.add("johan", "@jobs #job " + json.dumps({"chatId": chat_id, "prompt": "and again"}))
    poller.poll_once()
    assert [c["prompt"] for c in fake.calls] == ["ping", "and again"]
    assert len(codicent.replies("job-done")) == 2

    cancel = codicent.add("johan", "@jobs #cancel " + json.dumps({"chatId": chat_id}))
    codicent.add("mallory", "@jobs #cancel " + json.dumps({"chatId": chat_id}))
    poller.poll_once()
    poller.poll_once()
    (cancelled,) = codicent.replies("cancel-run")
    assert cancelled["jobId"] == cancel["id"] and cancelled["chatId"] == chat_id
    assert len(codicent.replies("job-rejected")) == 1


def test_kill_switch_stops_remote_jobs(codicent, tmp_path, sync_threads) -> None:
    poller, _, _, fake = _setup(codicent, tmp_path)
    poller.poll_once()
    stop()
    codicent.add("johan", _job(tmp_path))
    poller.poll_once()
    assert fake.calls == []
    assert "stopped" in codicent.replies("job-rejected")[0]["reason"]


def test_job_still_runs_once_when_status_rows_cannot_be_posted(codicent, tmp_path, sync_threads) -> None:
    poller, _, _, fake = _setup(codicent, tmp_path)
    poller.poll_once()
    codicent.add("johan", _job(tmp_path))
    codicent.fail_posts = True
    poller.poll_once()
    poller.poll_once()
    assert len(fake.calls) == 1  # the local state file is what prevents a second run
    assert codicent.replies("job-run") == []


def test_unreachable_server_is_retried_not_fatal(codicent, tmp_path, sync_threads) -> None:
    poller, _, _, fake = _setup(codicent, tmp_path)
    poller.poll_once()
    codicent.add("johan", _job(tmp_path))
    good = poller.intake.logbook.url
    poller.intake.logbook.url = "http://127.0.0.1:9"
    with pytest.raises(LogbookError):
        poller.poll_once()
    poller.intake.logbook.url = good
    assert poller.poll_once() == 1
    assert len(fake.calls) == 1


def test_requests_name_dint_as_user_agent(codicent) -> None:
    # codicent.com answers the default Python-urllib agent with 403 (Cloudflare 1010).
    CodicentClient(codicent.url, "johans-token", "jobs").get_messages("#job")
    assert len(codicent.agents) == 1 and next(iter(codicent.agents)).startswith("dint/")


def test_wrong_token_is_an_error(codicent) -> None:
    with pytest.raises(LogbookError, match="401"):
        CodicentClient(codicent.url, "nope", "jobs").get_messages("#job")


def test_run_loop_polls_until_stopped(codicent, tmp_path, sync_threads) -> None:
    poller, _, _, fake = _setup(codicent, tmp_path)
    poller.intake.interval = 0.05
    halt = threading.Event()
    thread = threading.Thread(target=poller.run, args=(halt,), daemon=True)
    thread.start()
    deadline = time.time() + 5
    while not poller.primed and time.time() < deadline:
        time.sleep(0.02)
    codicent.add("johan", _job(tmp_path))
    while not fake.calls and time.time() < deadline:
        time.sleep(0.02)
    halt.set()
    thread.join(timeout=5)
    assert len(fake.calls) == 1 and not thread.is_alive()


def _env(monkeypatch, codicent, tmp_path, **extra: str) -> None:
    values = {
        "DINT_INTAKE_URL": codicent.url,
        "DINT_INTAKE_PROJECT": "jobs",
        "DINT_INTAKE_TOKEN": "johans-token",
        "DINT_JOB_SENDERS": "johan",
        "DINT_JOB_ROOTS": str(tmp_path),
        **extra,
    }
    for name, value in values.items():
        if value:
            monkeypatch.setenv(name, value)


def test_start_does_nothing_without_an_intake() -> None:
    assert intake_mod.start(object()) is None


def test_start_refuses_to_poll_without_allowlists(monkeypatch, codicent, tmp_path, capsys) -> None:
    _env(monkeypatch, codicent, tmp_path, DINT_JOB_SENDERS="", DINT_JOB_ROOTS="")
    assert intake_mod.start(object()) is None
    err = capsys.readouterr().err
    assert "DINT_JOB_SENDERS is not set" in err and "DINT_JOB_ROOTS is not set" in err
    assert codicent.requests == []


def test_start_polls_with_a_remote_policy_even_beside_a_local_logbook(
    monkeypatch, codicent, tmp_path, sync_threads, capsys
) -> None:
    _env(monkeypatch, codicent, tmp_path, DINT_INTAKE_INTERVAL="2")
    fake = FakeEngine("claude", [[Event(type="text", text="pong"), Event(type="done")]])
    router = Router(store=ChatLog(MemoryLogbook(), project="local"), engines={"claude": fake})
    halt = intake_mod.start(router)
    assert halt is not None
    try:
        deadline = time.time() + 5
        while not codicent.requests and time.time() < deadline:
            time.sleep(0.02)
        time.sleep(0.2)  # let the priming round finish
        codicent.add("johan", _job(tmp_path))
        while not fake.calls and time.time() < deadline + 5:
            time.sleep(0.05)
    finally:
        halt.set()
    assert fake.calls and fake.calls[0]["policy"] == "read-only"
    assert "logbook remote" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"DINT_INTAKE_URL": "http://codicent.example"}, "must be https"),
        ({"DINT_INTAKE_URL": "codicent.example"}, "expected an https"),
        ({"DINT_INTAKE_TOKEN": ""}, "DINT_INTAKE_TOKEN is not set"),
        ({"DINT_INTAKE_PROJECT": ""}, "DINT_INTAKE_PROJECT is not set"),
        ({"DINT_INTAKE_INTERVAL": "soon"}, "expected a number"),
    ],
)
def test_bad_intake_config_is_named(monkeypatch, codicent, tmp_path, env, message) -> None:
    _env(monkeypatch, codicent, tmp_path)
    for name, value in env.items():
        monkeypatch.setenv(name, value) if value else monkeypatch.delenv(name)
    with pytest.raises(ValueError, match=message):
        Intake.from_env()


def test_age_reads_server_timestamps() -> None:
    now = datetime.now(timezone.utc)
    stamp = (now - timedelta(seconds=100)).strftime("%Y-%m-%dT%H:%M:%S")
    for value in (stamp, stamp + "Z", stamp + ".1234567", stamp + ".1234567Z", stamp + "+00:00"):
        age = intake_mod._age({"createdAt": value})
        assert age is not None and 98 < age < 103, value
    assert intake_mod._age({"createdAt": "yesterday"}) is None
    assert intake_mod._age({}) is None


def test_mcp_client_uses_tls_for_https_urls() -> None:
    assert McpLogbook("https://logbook.example").https is True
    assert McpLogbook("http://127.0.0.1:5100").https is False
