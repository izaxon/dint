from __future__ import annotations

import os
import shutil

from dint.envfile import home_dir
from dint.intake import Intake
from dint.logbook import LogbookError, default_logbook
from dint.logbook.rest import RestLogbook
from dint.policy import JobPolicy, stopped
from dint.router import ENGINES
from dint.runtime import jobs_url, pick_engine, serve_running


def run_status() -> int:
    url = os.environ.get("LOGBOOK_URL", "http://127.0.0.1:5100")
    project = os.environ.get("LOGBOOK_PROJECT", "dint")
    key = os.environ.get("LOGBOOK_API_KEY", "")
    env_path = os.environ.get("DINT_ENV_FILE") or ""
    print(f"home:      {home_dir()}")
    print(f"env file:  {env_path or '(none)'}")
    print(f"logbook:   {url}")
    print(f"project:   {project}")
    print(f"api key:   {'set' if key else 'MISSING'}")
    failed = 0

    logbook = default_logbook()
    rest = logbook if isinstance(logbook, RestLogbook) else RestLogbook(url, key)
    try:
        health = rest.health()
        print(f"health:    OK  {health.get('status')} project={health.get('project')}")
    except LogbookError as e:
        print(f"health:    FAIL  {e}")
        failed += 1

    try:
        rest.get_messages(length=1)
        print("auth:      OK")
    except LogbookError as e:
        print(f"auth:      FAIL  {e}")
        if "401" in str(e) or "Unauthorized" in str(e):
            print(
                "note:      this URL is another logbook's key. Run `dint` and it will "
                "start its own on the next free port, or put the server's key in ~/.dint/.env."
            )
        failed += 1

    hook = jobs_url()
    if serve_running():
        print(f"serve:     OK  {hook}")
    else:
        print(f"serve:     down  {hook}  (started on first dint)")

    try:
        job_policy = JobPolicy.from_env(project)
        print(f"jobs:      {'STOPPED (dint resume)' if stopped() else 'allowed'}; " + "; ".join(job_policy.describe()))
        for problem in job_policy.problems():
            print(f"note:      {problem} - every job will be rejected")
    except ValueError as e:
        print(f"jobs:      FAIL  {e}")
        failed += 1

    try:
        intake = Intake.from_env()
        if intake is None:
            print("intake:    off  (DINT_INTAKE_URL not set)")
        else:
            print(f"intake:    {intake.describe()}")
            remote_policy = intake.policy()
            print("           " + "; ".join(remote_policy.describe()))
            for problem in remote_policy.problems():
                print(f"note:      {problem} - the intake is not polled")
    except ValueError as e:
        print(f"intake:    FAIL  {e}")
        failed += 1

    engine = pick_engine()
    print(f"default:   {engine or 'NONE — install grok, claude, copilot, or codex'}")

    missing: list[str] = []
    for name in sorted(ENGINES):
        path = shutil.which(name)
        print(f"{name:10} {path or 'NOT ON PATH'}")
        if path is None:
            missing.append(name)
    if missing:
        print(f"note: missing CLIs (ok if unused): {', '.join(missing)}")
    return 1 if failed else 0
