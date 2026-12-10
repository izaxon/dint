from __future__ import annotations

import sys
import time

import pytest

from dint.engines.base import CliEngine, turn_timeout
from dint.logbook import ChatLog
from dint.router import Router
from dint.types import Event
from test_logbook import MemoryLogbook


class ScriptEngine(CliEngine):
    """A real subprocess: python -c <script>, one JSON-free line of stdout per event."""

    name = "claude"

    script = ""

    def __init__(self, script: str | None = None, binary: str | None = None) -> None:
        super().__init__(binary or sys.executable)
        if script is not None:
            self.script = script

    def argv(self, prompt, cwd, session_id, policy=None):
        return [self.binary, "-c", self.script]

    def parse_line(self, line, session_id):
        if line == "DONE":
            return [Event(type="done")]
        if line.startswith("ERR "):
            return [Event(type="error", text=line[4:])]
        return [Event(type="text", text=line)]


def _engine_class(script: str) -> CliEngine:
    """The router builds a fresh engine per turn from the class, so the script lives there."""
    return type("Scripted", (ScriptEngine,), {"script": script})()


def _run(engine: CliEngine, tmp_path, **kwargs) -> list[Event]:
    return list(engine.send("hi", cwd=str(tmp_path), session_id=None, **kwargs))


def test_hung_engine_is_killed_at_the_timeout(tmp_path) -> None:
    engine = ScriptEngine("import time; print('working', flush=True); time.sleep(60)")
    started = time.monotonic()
    events = _run(engine, tmp_path, timeout=0.5)
    assert time.monotonic() - started < 10
    assert events[0] == Event(type="text", text="working")
    assert events[-1].type == "error" and events[-1].text.startswith("timeout after 0.5s")
    assert engine._running is None


@pytest.mark.skipif(sys.platform == "win32", reason="process groups; Windows uses taskkill /T")
def test_timeout_also_kills_what_the_engine_started(tmp_path) -> None:
    marker = tmp_path / "child-survived"
    child = f"import time; time.sleep(1.5); open({str(marker)!r}, 'w').close()"
    script = (
        "import subprocess, sys, time; "
        f"subprocess.Popen([sys.executable, '-c', {child!r}]); "
        "time.sleep(60)"
    )
    events = _run(ScriptEngine(script), tmp_path, timeout=0.3)
    assert events[-1].text.startswith("timeout")
    time.sleep(2)
    assert not marker.exists()


def test_failed_engine_reports_what_it_wrote_to_stderr(tmp_path) -> None:
    engine = ScriptEngine("import sys; sys.stderr.write('Error: not logged in\\nRun: claude login\\n'); sys.exit(1)")
    events = _run(engine, tmp_path)
    errors = [e.text for e in events if e.type == "error"]
    assert errors == ["claude exited 1: Error: not logged in\nRun: claude login"]
    assert events[-1].type == "done"


def test_stderr_tail_is_bounded(tmp_path) -> None:
    engine = ScriptEngine("import sys; [sys.stderr.write(f'line {i}\\n') for i in range(500)]; sys.exit(2)")
    (error,) = [e.text for e in _run(engine, tmp_path) if e.type == "error"]
    assert "line 499" in error and "line 449" not in error and "line 450" in error


def test_missing_binary_is_a_clear_error_not_an_exception(tmp_path) -> None:
    engine = ScriptEngine(binary=str(tmp_path / "no-such-cli"))
    events = _run(engine, tmp_path)
    assert [e.type for e in events] == ["error"]
    assert "cannot start claude" in events[0].text and "no-such-cli" in events[0].text


def test_error_row_carries_engine_error_and_stderr(tmp_path) -> None:
    engine = _engine_class("import sys; print('ERR rate limited', flush=True); sys.stderr.write('retry later\\n'); sys.exit(1)")
    router = Router(store=ChatLog(MemoryLogbook(), project="dint"), engines={"claude": engine})
    chat_id = router.start_chat("claude", cwd=str(tmp_path))
    list(router.send(chat_id, "go"))
    (row,) = [t for t in router.list_turns(chat_id) if t["role"] == "error"]
    assert row["text"] == "rate limited\nclaude exited 1: retry later"


def test_job_timeout_reaches_the_engine_and_ends_in_an_error_row(tmp_path) -> None:
    engine = _engine_class("import time; time.sleep(60)")
    router = Router(store=ChatLog(MemoryLogbook(), project="dint"), engines={"claude": engine})
    chat_id = router.start_chat("claude", cwd=str(tmp_path))
    list(router.send(chat_id, "go", timeout=0.3))
    turns = router.list_turns(chat_id)
    assert turns[-1]["role"] == "error" and turns[-1]["text"].startswith("timeout after 0.3s")
    # The slot is free again: a hung turn no longer blocks the chat.
    assert chat_id not in router._active


def test_turn_timeout_machine_limit(monkeypatch) -> None:
    monkeypatch.delenv("DINT_TURN_TIMEOUT", raising=False)
    assert turn_timeout() == 3600
    assert turn_timeout(60) == 60
    assert turn_timeout(99999) == 3600
    monkeypatch.setenv("DINT_TURN_TIMEOUT", "0")
    assert turn_timeout() is None and turn_timeout(30) == 30
    monkeypatch.setenv("DINT_TURN_TIMEOUT", "120")
    assert turn_timeout(600) == 120
