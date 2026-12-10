from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
from collections import deque
from collections.abc import Iterator
from typing import IO

STDERR_LINES = 50


class CancelledError(RuntimeError):
    """Raised when a running engine turn is cancelled."""


class TurnTimeout(RuntimeError):
    """Raised when a turn ran past its time limit and was killed."""


class RunningProcess:
    def __init__(self, proc: subprocess.Popen[str], *, timeout: float | None = None) -> None:
        self.proc = proc
        self.timeout = timeout if timeout and timeout > 0 else None
        self._lock = threading.Lock()
        self._cancelled = False
        self._timed_out = False
        self._stderr: deque[str] = deque(maxlen=STDERR_LINES)
        self._stderr_thread = _collect(proc.stderr, self._stderr)
        self._timer: threading.Timer | None = None
        if self.timeout:
            self._timer = threading.Timer(self.timeout, self._expire)
            self._timer.daemon = True
            self._timer.start()

    @property
    def timed_out(self) -> bool:
        with self._lock:
            return self._timed_out

    def _expire(self) -> None:
        with self._lock:
            if self._cancelled or self.proc.poll() is not None:
                return
            self._timed_out = True
        _kill(self.proc)

    def stderr_tail(self) -> str:
        """The last lines the CLI wrote to stderr: usually why it failed."""
        if self._stderr_thread is not None:
            self._stderr_thread.join(timeout=2)
        return "\n".join(self._stderr).strip()

    @property
    def cancelled(self) -> bool:
        with self._lock:
            return self._cancelled

    def cancel(self) -> None:
        with self._lock:
            self._cancelled = True
        _kill(self.proc)

    def lines(self) -> Iterator[str]:
        stdout = self.proc.stdout
        if stdout is None:
            return
        try:
            for line in stdout:
                if self.cancelled:
                    raise CancelledError("turn cancelled")
                if self.timed_out:
                    break
                yield line.rstrip("\r\n")
        finally:
            if self._timer is not None:
                self._timer.cancel()
            try:
                stdout.close()
            except OSError:
                pass
            code = self.proc.poll()
            if code is None:
                if self.cancelled:
                    _kill(self.proc)
                else:
                    try:
                        self.proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        _kill(self.proc)
            if self.cancelled:
                raise CancelledError("turn cancelled")
            if self.timed_out:
                raise TurnTimeout(f"timeout after {self.timeout:g}s")


def spawn(
    argv: list[str],
    *,
    cwd: str,
    extra_env: dict[str, str] | None = None,
    timeout: float | None = None,
) -> RunningProcess:
    """Start an engine CLI. Raises OSError when it cannot be started at all."""
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["NO_COLOR"] = "1"
    if extra_env:
        env.update(extra_env)
    proc = subprocess.Popen(
        argv,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        bufsize=1,
        # Its own process group, so a kill reaches the helpers the CLI started.
        start_new_session=sys.platform != "win32",
    )
    return RunningProcess(proc, timeout=timeout)


def _collect(stream: IO[str] | None, into: deque[str]) -> threading.Thread | None:
    """Keep reading stderr so the CLI never blocks on a full pipe; remember the tail."""
    if stream is None:
        return None

    def _read() -> None:
        try:
            for line in stream:
                line = line.rstrip()
                if line:
                    into.append(line)
        except (OSError, ValueError):
            pass

    thread = threading.Thread(target=_read, daemon=True)
    thread.start()
    return thread


def _kill(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return
    _signal_group(proc, signal.SIGTERM)
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        _signal_group(proc, signal.SIGKILL)


def _signal_group(proc: subprocess.Popen[str], sig: int) -> None:
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError):
        try:
            proc.send_signal(sig)
        except (ProcessLookupError, OSError):
            pass
