from __future__ import annotations

import pytest

JOB_POLICY_ENV = (
    "DINT_JOB_SENDERS",
    "DINT_JOB_PROJECTS",
    "DINT_JOB_ROOTS",
    "DINT_JOB_CWD",
    "DINT_JOB_POLICY",
    "DINT_JOB_MAX_POLICY",
    "DINT_JOBS_STOPPED",
    "DINT_INTAKE_URL",
    "DINT_INTAKE_PROJECT",
    "DINT_INTAKE_TOKEN",
    "DINT_INTAKE_INTERVAL",
    "DINT_INTAKE_MAX_AGE",
)


@pytest.fixture(autouse=True)
def _isolated_webhook_secret(monkeypatch):
    # runtime.ensure_webhook_secret() writes the generated secret into os.environ.
    # Clearing it through monkeypatch makes that write undo itself after each test.
    monkeypatch.delenv("LOGBOOK_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("DINT_WEBHOOK_SECRET", raising=False)


@pytest.fixture(autouse=True)
def _isolated_job_policy(monkeypatch, tmp_path_factory):
    # The job policy reads the developer's env and ~/.dint/STOP; tests start from
    # a local Logbook, no allowlists and no kill switch.
    for name in JOB_POLICY_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("LOGBOOK_URL", raising=False)
    monkeypatch.setenv("DINT_HOME", str(tmp_path_factory.mktemp("dint-home")))
