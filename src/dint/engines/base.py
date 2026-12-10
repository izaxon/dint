"""JSONL CLI runner. Adapters only supply argv + line parser."""

from __future__ import annotations

from collections.abc import Iterator

import os

from dint.proc import CancelledError, RunningProcess, TurnTimeout, spawn
from dint.types import Event


class CliEngine:
    """Spawn a CLI, stream JSONL stdout into Event, cancel the process tree."""

    name: str

    def __init__(self, binary: str) -> None:
        self.binary = binary
        self._running: RunningProcess | None = None

    def argv(
        self, prompt: str, cwd: str, session_id: str | None, policy: str | None = None
    ) -> list[str]:
        """policy is None for a chat with no access mode: keep the adapter's own default."""
        raise NotImplementedError

    def parse_line(self, line: str, session_id: str | None) -> list[Event]:
        raise NotImplementedError

    def send(
        self,
        prompt: str,
        *,
        cwd: str,
        session_id: str | None,
        policy: str | None = None,
        timeout: float | None = None,
    ) -> Iterator[Event]:
        sid = session_id
        try:
            running = spawn(
                self.argv(prompt, cwd, session_id, policy),
                cwd=cwd,
                timeout=turn_timeout(timeout),
            )
        except OSError as e:
            yield Event(type="error", text=f"cannot start {self.name} ({self.binary}): {e}", session_id=sid)
            return
        self._running = running
        done = False
        failed = False
        try:
            for line in running.lines():
                for event in self.parse_line(line, sid):
                    if event.session_id:
                        sid = event.session_id
                    if event.type == "done":
                        done = True
                    elif event.type == "error":
                        failed = True
                    yield event
            code = running.proc.returncode
            if code not in (0, None) and not done:
                yield Event(type="error", text=_with_stderr(f"{self.name} exited {code}", running), session_id=sid)
            elif failed and running.stderr_tail():
                # The CLI reported an error itself; what it printed usually says why.
                yield Event(type="error", text=_with_stderr(f"{self.name} stderr", running), session_id=sid)
            if not done:
                yield Event(type="done", session_id=sid)
        except CancelledError:
            yield Event(type="error", text="cancelled", session_id=sid)
        except TurnTimeout as e:
            yield Event(type="error", text=_with_stderr(str(e), running), session_id=sid)
        finally:
            if self._running is running:
                self._running = None

    def cancel(self) -> None:
        if self._running is not None:
            self._running.cancel()


def turn_timeout(asked: float | None = None) -> float | None:
    """Seconds one turn may run. DINT_TURN_TIMEOUT is the limit on this machine
    (default one hour, 0 for none); a caller may ask for less, never for more."""
    try:
        limit = float(os.environ.get("DINT_TURN_TIMEOUT", "3600") or 0)
    except ValueError:
        limit = 3600.0
    if asked and asked > 0:
        return min(asked, limit) if limit > 0 else asked
    return limit if limit > 0 else None


def _with_stderr(message: str, running: RunningProcess) -> str:
    detail = running.stderr_tail()
    return f"{message}: {_clip(detail)}" if detail else message


def _clip(text: str, limit: int = 2000) -> str:
    return text if len(text) <= limit else "…" + text[-limit:]


class StubEngine:
    def __init__(self, name: str) -> None:
        self.name = name

    def send(self, prompt: str, *, cwd: str, session_id: str | None) -> Iterator[Event]:
        raise NotImplementedError(f"{self.name} adapter is a stub")

    def cancel(self) -> None:
        return
