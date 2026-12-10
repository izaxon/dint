"""Jobs from a hosted Codicent project, fetched by polling.

`dint serve` normally hears about a #job through a webhook from the Logbook on
this machine. A webhook cannot reach a PC behind a home router, so for jobs
posted somewhere else dint asks instead: every few seconds it reads the newest
`#job` and `#cancel` messages of one Codicent project over HTTPS. Nothing
listens on this machine and no port is opened.

Only the request and short status rows live in that project (#job-run,
#job-rejected, #cancel-run, #job-done, #job-failed). The chat itself, with its
tool calls, stays in the local Logbook.

  DINT_INTAKE_URL        the Codicent server, e.g. https://codicent.com
  DINT_INTAKE_PROJECT    the project to read jobs from
  DINT_INTAKE_TOKEN      API token that may read and post in that project
  DINT_INTAKE_INTERVAL   seconds between polls (default 15, at least 2)
  DINT_INTAKE_MAX_AGE    a job older than this many seconds is rejected
                         instead of run (default 900, 0 = no limit)

The intake is always treated as remote by the job policy: nothing runs until
DINT_JOB_SENDERS and DINT_JOB_ROOTS are set, and jobs get read-only access
unless DINT_JOB_POLICY / DINT_JOB_MAX_POLICY allow more.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dint import __version__
from dint.envfile import home_dir
from dint.logbook.rest import LogbookError
from dint.policy import LOOPBACK_HOSTS, JobPolicy

DEFAULT_INTERVAL = 15.0
MIN_INTERVAL = 2.0
DEFAULT_MAX_AGE = 900.0
PAGE = 50
PRIME_PAGES = 20
SEEN_LIMIT = 2000
MAX_ATTEMPTS = 5


class CodicentClient:
    """The three calls dint needs from a Codicent server, shaped like a Logbook client."""

    def __init__(self, url: str, token: str, project: str) -> None:
        self.url = url.rstrip("/")
        self.token = token
        self.project = project

    def get_messages(
        self, search: str | None = None, *, start: int = 0, length: int = 100
    ) -> list[dict]:
        query = {
            "project": self.project,
            "start": str(start),
            "length": str(length),
            "includeContent": "true",
        }
        if search:
            query["search"] = search
        data = self._request("GET", "/app/GetChatMessages?" + urllib.parse.urlencode(query))
        return _rows(data)

    def get_children(self, message_id: str) -> list[dict]:
        query = urllib.parse.urlencode({"messageId": message_id})
        return _rows(self._request("GET", "/app/GetChildMessages?" + query))

    def post_message(self, message: str, parent_id: str | None = None) -> dict:
        body: dict[str, Any] = {"content": message, "type": "info", "isNew": False}
        if parent_id:
            body["parentId"] = parent_id
        data = self._request("POST", "/app/AddChatMessage", body)
        if isinstance(data, dict):
            return data
        return {"id": str(data)} if data else {}

    def _request(self, method: str, path: str, body: dict | None = None) -> Any:
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self.token}",
            # codicent.com sits behind a filter that turns away the default Python-urllib agent.
            "User-Agent": f"dint/{__version__}",
        }
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.url + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:200]
            raise LogbookError(f"intake HTTP {e.code} {path.split('?')[0]}: {detail}") from e
        except OSError as e:
            raise LogbookError(f"cannot reach intake {self.url} ({e})") from e
        if not raw.strip():
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw.strip().strip('"')


class Intake:
    """Where remote jobs come from and where their status rows go."""

    reports_results = True
    # Codicent acts on tags (#chat, #ai, ...), so replies carry only their status tag.
    plain_tags = True

    def __init__(
        self,
        logbook: Any,
        project: str,
        *,
        interval: float = DEFAULT_INTERVAL,
        max_age: float = DEFAULT_MAX_AGE,
        url: str = "",
    ) -> None:
        self.logbook = logbook
        self.project = project
        self.interval = interval
        self.max_age = max_age
        self.url = url

    @classmethod
    def from_env(cls) -> Intake | None:
        """The configured intake, or None when DINT_INTAKE_URL is not set."""
        url = os.environ.get("DINT_INTAKE_URL", "").strip()
        if not url:
            return None
        parsed = urllib.parse.urlparse(url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in {"http", "https"} or not host:
            raise ValueError(f"DINT_INTAKE_URL={url}: expected an https:// address")
        if parsed.scheme != "https" and host not in LOOPBACK_HOSTS:
            raise ValueError("DINT_INTAKE_URL must be https; the token would travel in clear text")
        project = os.environ.get("DINT_INTAKE_PROJECT", "").strip().lstrip("@")
        token = os.environ.get("DINT_INTAKE_TOKEN", "").strip()
        if not project:
            raise ValueError("DINT_INTAKE_PROJECT is not set")
        if not token:
            raise ValueError("DINT_INTAKE_TOKEN is not set")
        interval = max(MIN_INTERVAL, _number("DINT_INTAKE_INTERVAL", DEFAULT_INTERVAL))
        max_age = max(0.0, _number("DINT_INTAKE_MAX_AGE", DEFAULT_MAX_AGE))
        return cls(
            CodicentClient(url, token, project), project, interval=interval, max_age=max_age, url=url
        )

    def policy(self) -> JobPolicy:
        return JobPolicy.from_env(self.project, remote=True)

    def describe(self) -> str:
        age = f"{self.max_age:g}s" if self.max_age else "none"
        return f"{self.url} project {self.project}, every {self.interval:g}s, max job age {age}"


class Poller:
    """Reads new #job and #cancel rows from the intake and hands them to the job handler.

    Ids it has dealt with are kept in a file, so a restart or a failed status
    post never runs a job twice. On its very first poll it only takes note of
    what is already there: history from before dint was connected is not run.
    """

    def __init__(
        self,
        intake: Intake,
        router: Any,
        policy: JobPolicy | None = None,
        *,
        state_path: Path | None = None,
    ) -> None:
        self.intake = intake
        self.router = router
        self.policy = policy or intake.policy()
        self.state_path = state_path or state_file(intake)
        self.primed = False
        self.seen: list[str] = []
        self._seen: set[str] = set()
        self._attempts: dict[str, int] = {}
        self._load()

    def poll_once(self) -> int:
        """One round. Returns how many jobs and cancels it handed over."""
        from dint import jobs

        pages = 1 if self.primed else PRIME_PAGES
        rows: dict[str, dict] = {}
        for tag in (jobs.JOB_TAG, jobs.CANCEL_TAG):
            for row in self._fetch(f"#{tag}", pages):
                rows.setdefault(_id(row), row)
        rows.pop("", None)
        if not self.primed:
            for message_id in rows:
                self._mark(message_id)
            self.primed = True
            self._save()
            return 0

        handed = 0
        fresh = [r for mid, r in rows.items() if mid not in self._seen]
        for row in sorted(fresh, key=lambda r: str(r.get("createdAt") or "")):
            message_id = _id(row)
            content = str(row.get("content") or "")
            job = jobs.parse_job(content)
            if job is None and not jobs.parse_cancel(content):
                self._mark(message_id)  # one of dint's own replies, or not a command
                continue
            age = _age(row)
            if self.intake.max_age and age is not None and age > self.intake.max_age:
                reason = (
                    f"posted {int(age)}s ago, which is past DINT_INTAKE_MAX_AGE="
                    f"{self.intake.max_age:g}s; post it again if it should still run"
                )
                if self.policy.refuses(sender=jobs._sender(row), project=self.intake.project) == "":
                    jobs._reject(
                        self.intake, message_id, reason, jobs._sender(row), job or {"engine": "", "cwd": ""}
                    )
                print(f"intake {message_id} expired: {reason}", file=sys.stderr, flush=True)
                self._mark(message_id)
                continue
            try:
                jobs.handle_row(row, self.router, self.policy, self.intake)
            except Exception as e:
                n = self._attempts[message_id] = self._attempts.get(message_id, 0) + 1
                print(f"intake {message_id} failed (attempt {n}): {e}", file=sys.stderr, flush=True)
                if n < MAX_ATTEMPTS:
                    continue
            self._attempts.pop(message_id, None)
            self._mark(message_id)
            handed += 1
        if fresh:
            self._save()
        return handed

    def run(self, stop: threading.Event) -> None:
        failing = False
        while not stop.is_set():
            try:
                self.poll_once()
                if failing:
                    print("intake reachable again", flush=True)
                failing = False
            except Exception as e:
                if not failing:  # say it once, not every round
                    print(f"intake poll failed: {e}", file=sys.stderr, flush=True)
                failing = True
            stop.wait(self.intake.interval)

    def _fetch(self, search: str, pages: int) -> list[dict]:
        out: list[dict] = []
        for page in range(pages):
            batch = self.intake.logbook.get_messages(search, start=page * PAGE, length=PAGE)
            out.extend(batch)
            if len(batch) < PAGE:
                break
        return out

    def _mark(self, message_id: str) -> None:
        if message_id and message_id not in self._seen:
            self._seen.add(message_id)
            self.seen.append(message_id)
            if len(self.seen) > SEEN_LIMIT:
                # Old ids have left the first page of results long ago.
                self.seen = self.seen[-SEEN_LIMIT // 2 :]
                self._seen = set(self.seen)

    def _load(self) -> None:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        self.primed = bool(data.get("primed"))
        self.seen = [str(i) for i in data.get("seen") or []]
        self._seen = set(self.seen)

    def _save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"primed": self.primed, "seen": self.seen}), encoding="utf-8"
        )
        os.replace(tmp, self.state_path)


def start(router: Any) -> threading.Event | None:
    """Start polling in a background thread if an intake is configured and usable.

    Returns the event that stops it, or None when nothing was started.
    """
    try:
        intake = Intake.from_env()
        if intake is None:
            return None
        policy = intake.policy()
    except ValueError as e:
        print(f"intake: {e} - not polling", file=sys.stderr, flush=True)
        return None
    problems = policy.problems()
    if problems:
        print(
            f"intake: {'; '.join(problems)} - not polling {intake.url}. "
            "Jobs from another machine need a sender and a folder allowlist.",
            file=sys.stderr,
            flush=True,
        )
        return None
    print(f"intake: {intake.describe()}", flush=True)
    print("intake policy: " + "; ".join(policy.describe()), flush=True)
    stop = threading.Event()
    poller = Poller(intake, router, policy)
    threading.Thread(target=poller.run, args=(stop,), name="dint-intake", daemon=True).start()
    return stop


def state_file(intake: Intake) -> Path:
    host = urllib.parse.urlparse(intake.url).hostname or "intake"
    name = "".join(c if c.isalnum() or c in "-." else "_" for c in f"{host}-{intake.project}")
    return home_dir() / f"intake-{name}.json"


def _rows(data: Any) -> list[dict]:
    if isinstance(data, dict):
        data = data.get("messages") or data.get("items") or []
    if not isinstance(data, list):
        return []
    # Codicent names the poster `nickname`; the job handler reads `userId`.
    return [{**row, "userId": row.get("nickname") or ""} for row in data if isinstance(row, dict)]


def _id(row: dict) -> str:
    return str(row.get("id") or "")


def _age(row: dict) -> float | None:
    """Seconds since the row was posted, by the server's timestamp; None if unreadable."""
    raw = str(row.get("createdAt") or "").strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    head, dot, rest = raw.partition(".")
    if dot:  # trim fractions longer than microseconds
        digits = ""
        while rest and rest[0].isdigit():
            digits, rest = digits + rest[0], rest[1:]
        raw = f"{head}.{digits[:6]}{rest}"
    try:
        when = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - when).total_seconds()


def _number(env: str, default: float) -> float:
    raw = os.environ.get(env, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as e:
        raise ValueError(f"{env}={raw}: expected a number of seconds") from e
