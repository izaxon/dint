"""Webhook-driven jobs: Logbook #job -> start_chat + send."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

from dint import __version__
from dint.envfile import home_env_path
from dint.logbook import extract_json, format_content
from dint.logbook.mcp import McpLogbook
from dint.policy import POLICIES, JobPolicy, project_of, stopped
from dint.router import ENGINES, Router
from dint.runtime import webhook_secret

JOB_TAG = "job"
ACK_TAG = "job-run"
REJECT_TAG = "job-rejected"
CANCEL_TAG = "cancel"
CANCEL_ACK_TAG = "cancel-run"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
MAX_BODY = 1_000_000
_job_lock = threading.Lock()


class JobRejected(RuntimeError):
    """dint serve refused the job; the message is its reason."""


def post_job(
    router: Router, engine: str, prompt: str, cwd: str = ".", *, policy: str = "", chat_id: str = ""
) -> str:
    """Post a #job. With chat_id it continues that chat instead of starting one."""
    engine = engine.strip().lower()
    if engine not in ENGINES:
        raise ValueError(f"unknown engine: {engine}")
    prompt = prompt.strip()
    if not prompt:
        raise ValueError("prompt is required")
    job = {
        "engine": engine,
        "cwd": os.path.abspath(cwd),
        "prompt": prompt,
    }
    if policy:
        if policy not in POLICIES:
            raise ValueError(f"unknown policy: {policy}")
        job["policy"] = policy
    if chat_id:
        # The chat already has its folder and access mode.
        job = {"engine": engine, "chatId": chat_id, "prompt": prompt}
    content = format_content(router.store.project, [JOB_TAG, engine], job)
    result = router.store.logbook.post_message(content)
    return str(result.get("id") or result.get("Id") or "")


def wait_for_job_chat(router: Router, job_id: str, *, timeout: float = 20) -> str | None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        chat_id = _chat_id_for_job(router, job_id)
        if chat_id:
            return chat_id
        reason = _rejection_for_job(router, job_id)
        if reason:
            raise JobRejected(reason)
        time.sleep(0.4)
    return None


def _chat_id_for_job(router: Router, job_id: str) -> str | None:
    for item in router.store.logbook.get_messages(f"#{ACK_TAG}", length=50):
        parent = str(item.get("parentId") or item.get("ParentId") or "")
        rec = extract_json(str(item.get("content") or item.get("Content") or "")) or {}
        if rec.get("jobId") == job_id or parent == job_id:
            chat_id = rec.get("chatId")
            if chat_id:
                return str(chat_id)
    return None


def post_cancel(router: Router, chat_id: str) -> str:
    """Ask whichever dint serve is running this chat's turn to stop it."""
    content = format_content(router.store.project, [CANCEL_TAG], {"chatId": chat_id})
    result = router.store.logbook.post_message(content)
    return str(result.get("id") or result.get("Id") or "")


def parse_cancel(content: str, tags: list[str] | None = None) -> str | None:
    """The chat id a #cancel message names, from its JSON or as its only word."""
    names = {_norm_tag(t) for t in (tags or [])}
    if not names:
        names = {part[1:].lower() for part in content.split() if part.startswith("#")}
    if CANCEL_TAG not in names or names & {JOB_TAG, ACK_TAG, REJECT_TAG, CANCEL_ACK_TAG}:
        return None
    payload = extract_json(content) or {}
    chat_id = str(payload.get("chatId") or "").strip() or _strip_meta(content).strip()
    return chat_id if chat_id and " " not in chat_id else None


def _reply_for(router: Router, message_id: str, tag: str) -> dict[str, Any] | None:
    for item in router.store.logbook.get_messages(f"#{tag}", length=50):
        parent = str(item.get("parentId") or item.get("ParentId") or "")
        rec = extract_json(str(item.get("content") or item.get("Content") or "")) or {}
        if rec.get("jobId") == message_id or parent == message_id:
            return rec
    return None


def _rejection_for_job(router: Router, job_id: str) -> str | None:
    for item in router.store.logbook.get_messages(f"#{REJECT_TAG}", length=50):
        parent = str(item.get("parentId") or item.get("ParentId") or "")
        rec = extract_json(str(item.get("content") or item.get("Content") or "")) or {}
        if rec.get("jobId") == job_id or parent == job_id:
            return str(rec.get("reason") or "rejected")
    return None


def parse_job(content: str, tags: list[str] | None = None) -> dict[str, str] | None:
    """engine, prompt, cwd and policy as the message states them; cwd and policy may be empty.

    A job with chatId continues that chat and may leave the engine out.
    Whether the job may run, and where, is decided by JobPolicy.check.
    """
    names = {_norm_tag(t) for t in (tags or [])}
    if not names:
        names = {part[1:].lower() for part in content.split() if part.startswith("#")}
    if JOB_TAG not in names or names & {ACK_TAG, REJECT_TAG, CANCEL_ACK_TAG}:
        return None
    payload = extract_json(content) or {}
    engine = str(payload.get("engine") or "").strip().lower()
    if not engine:
        engine = next((e for e in ENGINES if e in names), "")
    prompt = str(payload.get("prompt") or payload.get("text") or "").strip()
    if not prompt:
        prompt = _strip_meta(content).strip()
    chat_id = str(payload.get("chatId") or "").strip()
    if not prompt or (engine not in ENGINES and not (chat_id and not engine)):
        return None
    return {
        "chatId": chat_id,
        "engine": engine,
        "cwd": str(payload.get("cwd") or "").strip(),
        "prompt": prompt,
        "policy": str(payload.get("policy") or "").strip().lower(),
        "timeout": str(payload.get("timeout") or "").strip(),
    }


def handle_event(
    payload: dict[str, Any], router: Router, policy: JobPolicy | None = None
) -> str | None:
    """Run the #job a webhook points at, if this machine's job policy allows it.

    The webhook only names a message id. The job itself is always read back from
    Logbook, so a request can never smuggle in its own engine, cwd or prompt.
    A refused job gets a #job-rejected reply with the reason and returns None.
    """
    event_type = _pick(payload, "eventType")
    if event_type and str(event_type) not in {"message.created"}:
        return None
    data = _pick(payload, "data")
    if not isinstance(data, dict):
        data = payload
    message_id = str(_pick(data, "messageId", "id") or "")
    if not message_id:
        return None
    hinted = _as_tags(_pick(data, "tags"))
    if hinted and not {JOB_TAG, CANCEL_TAG} & {_norm_tag(t) for t in hinted}:
        return None
    row = _fetch_message(router, message_id)
    if row is None:
        print(f"job {message_id} not found in logbook; ignored", file=sys.stderr, flush=True)
        return None
    content = str(row.get("content") or row.get("Content") or "")
    tags = _as_tags(row.get("tags") or row.get("Tags"))
    policy = policy or JobPolicy.from_env(router.store.project)
    cancel_chat = parse_cancel(content, tags)
    if cancel_chat:
        return _handle_cancel(router, policy, message_id, cancel_chat, row, content)
    job = parse_job(content, tags)
    if job is None:
        return None
    with _job_lock:
        existing = _chat_id_for_job(router, message_id)
        if existing:
            print(f"job {message_id} already chat {existing}", flush=True)
            return existing
        if _rejection_for_job(router, message_id):
            return None
        started = getattr(router, "_started_jobs", None)
        if started is None:
            started = set()
            router._started_jobs = started
        if message_id in started:
            return None
        started.add(message_id)
    sender = _sender(row)

    def refuse(reason: str) -> None:
        _reject(router, message_id, reason, sender, job)
        print(f"job {message_id} rejected: {reason}", file=sys.stderr, flush=True)

    chat_id = job["chatId"]
    if chat_id:
        job, reason = _continued(router, job)
        if reason:
            refuse(reason)
            return None
    decision = policy.check(job, sender=sender, project=project_of(content))
    if not decision.ok:
        refuse(decision.reason)
        return None
    if chat_id:
        if decision.policy and decision.policy != job["policy"]:
            # The chat predates access modes; it would run with the engine's own defaults.
            refuse(f"chat {chat_id} has no access mode and this machine requires {decision.policy}")
            return None
        with _job_lock:
            if chat_id in router._active or chat_id in _busy(router):
                refuse(f"chat {chat_id} already has a running turn")
                return None
            _busy(router).add(chat_id)
    else:
        job = {**job, "cwd": decision.cwd, "policy": decision.policy or ""}
        chat_id = router.start_chat(job["engine"], job["cwd"], policy=decision.policy)
        _busy(router).add(chat_id)
    _ack(router, message_id, chat_id, job, sender)
    print(
        f"job {message_id} -> chat {chat_id} sender={sender or '-'} "
        f"policy={decision.policy or 'engine default'} cwd={job['cwd']}",
        flush=True,
    )
    threading.Thread(
        target=_run_send,
        args=(router, chat_id, job["prompt"], _seconds(job.get("timeout"))),
        daemon=True,
        name=f"dint-job-{chat_id}",
    ).start()
    return chat_id


def _busy(router: Router) -> set[str]:
    """Chats with a job turn accepted but not finished; closes the gap before Router.send starts."""
    busy = getattr(router, "_job_chats", None)
    if busy is None:
        busy = set()
        router._job_chats = busy
    return busy


def _continued(router: Router, job: dict[str, str]) -> tuple[dict[str, str], str]:
    """A job that continues a chat takes engine, folder and access mode from the chat."""
    chat_id = job["chatId"]
    try:
        chat = router.get_chat(chat_id)
    except KeyError:
        return job, f"unknown chat {chat_id}"
    if job["engine"] and job["engine"] != chat.engine:
        return job, f"chat {chat_id} runs {chat.engine}, not {job['engine']}"
    if job["cwd"] and os.path.realpath(job["cwd"]) != os.path.realpath(chat.cwd):
        return job, f"chat {chat_id} runs in {chat.cwd}"
    if job["policy"] and job["policy"] != (chat.policy or ""):
        return job, f"chat {chat_id} keeps the access mode it was started with ({chat.policy or 'none'})"
    if chat.engine == "codex" and chat.policy:
        return job, "codex cannot keep an access mode on a resumed turn; start a new chat"
    return {**job, "engine": chat.engine, "cwd": chat.cwd, "policy": chat.policy or ""}, ""


def _handle_cancel(
    router: Router, policy: JobPolicy, message_id: str, chat_id: str, row: dict[str, Any], content: str
) -> None:
    with _job_lock:
        if _reply_for(router, message_id, CANCEL_ACK_TAG) or _rejection_for_job(router, message_id):
            return None
    sender = _sender(row)
    refusal = policy.refuses(sender=sender, project=project_of(content))
    if refusal:
        _reject(router, message_id, refusal, sender, {"engine": "", "cwd": ""})
        print(f"cancel {message_id} rejected: {refusal}", file=sys.stderr, flush=True)
        return None
    running = chat_id in router._active
    if running:
        router.cancel(chat_id)
    status = "cancelling" if running else "not-running"
    reply = format_content(
        router.store.project,
        [CANCEL_ACK_TAG, f"chat-{chat_id}"],
        {"jobId": message_id, "chatId": chat_id, "status": status, "sender": sender},
    )
    try:
        router.store.logbook.post_message(reply, parent_id=message_id)
    except Exception as e:
        print(f"cancel reply not logged: {e}", file=sys.stderr, flush=True)
    print(f"cancel {message_id} chat {chat_id} {status} sender={sender or '-'}", flush=True)
    return None


def serve(host: str = "127.0.0.1", port: int = 8787, *, register: bool = True) -> None:
    secret = webhook_secret()
    if not secret:
        raise RuntimeError("LOGBOOK_WEBHOOK_SECRET is not set; dint serve only runs signed webhooks")
    router = Router()
    policy = JobPolicy.from_env(router.store.project)
    httpd = ThreadingHTTPServer((host, port), _handler(router, secret=secret, host=host, policy=policy))
    hook = f"http://{host}:{port}/webhook"
    print(f"dint jobs listening on {hook}", flush=True)
    print("job policy: " + "; ".join(policy.describe()), flush=True)
    for problem in policy.problems():
        print(f"job policy: {problem} - every job will be rejected", file=sys.stderr, flush=True)
    thread = threading.Thread(target=httpd.serve_forever, name="dint-serve", daemon=True)
    thread.start()
    threading.Thread(target=_watch_stop, args=(router,), name="dint-stop", daemon=True).start()
    if register:
        _try_register(hook, secret)
    else:
        print(
            f"set LOGBOOK_WEBHOOK_URL={hook} and LOGBOOK_WEBHOOK_SECRET "
            f"(from {home_env_path()}) on logbook-server",
            flush=True,
        )
    try:
        while thread.is_alive():
            thread.join(timeout=0.5)
    except KeyboardInterrupt:
        httpd.shutdown()
        print("stopped", flush=True)


def _watch_stop(router: Router, *, interval: float = 1.0, rounds: int | None = None) -> None:
    """The kill switch reaches turns that are already running, not only new jobs."""
    was_stopped = False
    while rounds is None or rounds > 0:
        now = stopped()
        if now:
            n = router.cancel_all()
            if n or not was_stopped:
                print(f"jobs stopped; cancelled {n} running turn(s)", file=sys.stderr, flush=True)
        elif was_stopped:
            print("jobs resumed", flush=True)
        was_stopped = now
        if rounds is not None:
            rounds -= 1
        time.sleep(interval)


def _handler(
    router: Router, *, secret: str, host: str = "127.0.0.1", policy: JobPolicy | None = None
) -> type[BaseHTTPRequestHandler]:
    seen: set[str] = set()
    loopback_only = host in LOOPBACK_HOSTS

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:
            line = fmt % args
            if "/health" in line:
                return
            sys.stderr.write("%s\n" % line)

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path in {"/", "/health"}:
                self._ok({"ok": True, "service": "dint-serve", "version": __version__, "pid": os.getpid()})
                return
            self.send_error(404)

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path not in {"/", "/webhook", "/jobs"}:
                self.send_error(404)
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY:
                self.close_connection = True
                self.send_error(413, "body too large")
                return
            # Read the body before any refusal: closing with unread bytes resets the socket.
            body = self.rfile.read(length) if length else b"{}"
            refusal = _refuse_request(dict(self.headers), loopback_only=loopback_only)
            if refusal:
                self.send_error(*refusal)
                return
            if not _signature_ok(body, dict(self.headers), secret):
                self.send_error(401, "bad signature")
                return
            raw = body.decode("utf-8", "replace")
            try:
                payload = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                self.send_error(400, "invalid json")
                return
            data = payload.get("data") or payload.get("Data") or {}
            event_id = str(
                payload.get("eventId")
                or payload.get("EventId")
                or (data.get("messageId") if isinstance(data, dict) else "")
                or ""
            )
            if event_id and event_id in seen:
                self._ok({"ok": True, "duplicate": True})
                return
            if event_id:
                seen.add(event_id)
                if len(seen) > 500:
                    seen.clear()
            try:
                chat_id = handle_event(payload, router, policy)
            except Exception as e:
                print(f"job error: {e}", file=sys.stderr, flush=True)
                self.send_error(500, str(e)[:200])
                return
            self._ok({"ok": True, "chatId": chat_id})

        def _ok(self, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


def _seconds(value: str | None) -> float | None:
    try:
        seconds = float(value or 0)
    except ValueError:
        return None
    return seconds if seconds > 0 else None


def _run_send(router: Router, chat_id: str, prompt: str, timeout: float | None = None) -> None:
    try:
        print(f"job chat {chat_id} starting", flush=True)
        n_text = 0
        for event in router.send(chat_id, prompt, **({"timeout": timeout} if timeout else {})):
            if event.type == "text" and event.text:
                n_text += 1
        bot = next((t for t in reversed(router.list_turns(chat_id)) if t.get("role") == "bot"), None)
        if bot and bot.get("text"):
            preview = str(bot["text"]).replace("\n", " ")[:80]
            print(f"job chat {chat_id} done {preview}", flush=True)
        else:
            print(f"job chat {chat_id} done (no bot text, chunks={n_text})", flush=True)
    except Exception as e:
        print(f"job chat {chat_id} failed: {e}", file=sys.stderr, flush=True)
    finally:
        _busy(router).discard(chat_id)


def _reject(router: Router, job_id: str, reason: str, sender: str, job: dict[str, str]) -> None:
    content = format_content(
        router.store.project,
        [REJECT_TAG, job["engine"]] if job["engine"] else [REJECT_TAG],
        {
            "jobId": job_id,
            "status": "rejected",
            "reason": reason,
            "sender": sender,
            "engine": job["engine"],
            "cwd": job.get("cwd") or "",
        },
    )
    try:
        router.store.logbook.post_message(content, parent_id=job_id or None)
    except Exception as e:
        print(f"job rejection not logged: {e}", file=sys.stderr, flush=True)


def _sender(row: dict[str, Any]) -> str:
    """Who posted the job, as Logbook reports it.

    A local logbook-server stores the userId the client sent, so there it is a
    label, not proof; the API key is what keeps strangers out.
    """
    return str(row.get("userId") or row.get("UserId") or "").strip()


def _ack(router: Router, job_id: str, chat_id: str, job: dict[str, str], sender: str = "") -> None:
    content = format_content(
        router.store.project,
        [ACK_TAG, job["engine"], f"chat-{chat_id}"],
        {
            "chatId": chat_id,
            "engine": job["engine"],
            "cwd": job["cwd"],
            "jobId": job_id,
            "sender": sender,
            "policy": job.get("policy") or "",
        },
    )
    try:
        router.store.logbook.post_message(content, parent_id=job_id or None)
    except Exception as e:
        print(f"job ack failed: {e}", file=sys.stderr, flush=True)


def _fetch_message(router: Router, message_id: str) -> dict[str, Any] | None:
    """The message with exactly this id, or None. Never a near match."""
    logbook = router.store.logbook
    getter = getattr(logbook, "get_message", None)
    rows = [getter(message_id)] if callable(getter) else logbook.get_messages(message_id, length=20)
    for row in rows:
        if isinstance(row, dict) and _row_id(row) == message_id:
            return row
    return None


def _row_id(row: dict[str, Any]) -> str:
    return str(row.get("id") or row.get("Id") or "")


def _try_register(hook: str, secret: str) -> None:
    url = os.environ.get("LOGBOOK_URL", "http://127.0.0.1:5100")
    key = os.environ.get("LOGBOOK_API_KEY", "")
    try:
        mcp = McpLogbook(url, key)
        try:
            # Registrations stack up per serve restart; drop the old (maybe unsigned) ones.
            mcp.unregister_webhook(hook)
        except Exception:
            pass
        mcp.register_webhook(hook, secret=secret, event_types="message.created")
        print(f"registered webhook at logbook: {hook}", flush=True)
    except Exception as e:
        print(
            f"could not register webhook ({e}). Start logbook-server with "
            f"LOGBOOK_WEBHOOK_URL={hook} and LOGBOOK_WEBHOOK_SECRET from {home_env_path()}",
            file=sys.stderr,
            flush=True,
        )


def _header(headers: dict[str, str], name: str) -> str:
    name = name.lower()
    for key, value in headers.items():
        if key.lower() == name:
            return str(value)
    return ""


def _refuse_request(headers: dict[str, str], *, loopback_only: bool) -> tuple[int, str] | None:
    """Logbook posts JSON server-to-server. Turn away anything a browser can send."""
    if _header(headers, "Origin"):
        return 403, "browser requests are not accepted"
    content_type = _header(headers, "Content-Type").split(";")[0].strip().lower()
    if content_type != "application/json":
        return 415, "expected application/json"
    if loopback_only:
        host = urlparse("//" + _header(headers, "Host")).hostname or ""
        if host.lower() not in LOOPBACK_HOSTS:
            return 403, "unexpected Host header"
    return None


def _signature_ok(body: bytes, headers: dict[str, str], secret: str) -> bool:
    if not secret:
        return False
    got = _header(headers, "X-Logbook-Signature")
    if not got:
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, got)


def _pick(obj: dict[str, Any], *names: str) -> Any:
    lower = {str(k).lower(): v for k, v in obj.items()}
    for name in names:
        value = lower.get(name.lower())
        if value is not None:
            return value
    return None


def _as_tags(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    return [str(t) for t in value]


def _norm_tag(tag: str) -> str:
    return str(tag).strip().lstrip("#").lower()


def _strip_meta(content: str) -> str:
    parts: list[str] = []
    for token in content.split():
        if token.startswith("#") or token.startswith("@"):
            continue
        if token.startswith("{"):
            break
        parts.append(token)
    return " ".join(parts)
