"""Who may run a #job, where, and with how much access.

A #job is a prompt that an engine CLI runs on this machine, so `dint serve`
checks every job before it starts an engine. Against a Logbook on this machine
the defaults stay permissive: the Logbook API key is the boundary. Against any
other Logbook nothing runs until senders and roots are configured, and jobs get
the lowest access mode unless this machine allows more.

  DINT_JOB_SENDERS      comma-separated sender ids that may run jobs
  DINT_JOB_PROJECTS     comma-separated projects jobs may be addressed to
                        (default: LOGBOOK_PROJECT)
  DINT_JOB_ROOTS        folders jobs may run in (os.pathsep-separated)
  DINT_JOB_CWD          folder for a job that names none
  DINT_JOB_POLICY       access mode for a job that names none
  DINT_JOB_MAX_POLICY   highest access mode a job may ask for
  DINT_JOBS_STOPPED     1 = run nothing (same as `dint stop`)
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from dint.envfile import home_dir

POLICIES = ("read-only", "workspace-write", "full-access")
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


@dataclass(frozen=True)
class Decision:
    ok: bool
    reason: str = ""
    cwd: str = ""
    policy: str | None = None


@dataclass(frozen=True)
class JobPolicy:
    remote: bool
    projects: frozenset[str]
    senders: frozenset[str] | None = None
    roots: tuple[str, ...] | None = None
    default_cwd: str = ""
    default_policy: str | None = None
    max_policy: str = "full-access"

    @classmethod
    def from_env(cls, project: str = "", *, remote: bool | None = None) -> JobPolicy:
        """remote=True for a channel that is never this machine's own Logbook."""
        if remote is None:
            remote = is_remote(os.environ.get("LOGBOOK_URL", ""))
        projects = _names(os.environ.get("DINT_JOB_PROJECTS", "")) or _names(project)
        senders = _names(os.environ.get("DINT_JOB_SENDERS", ""))
        roots = tuple(
            _real(p) for p in os.environ.get("DINT_JOB_ROOTS", "").split(os.pathsep) if p.strip()
        )
        default = _policy_name("DINT_JOB_POLICY")
        ceiling = _policy_name("DINT_JOB_MAX_POLICY")
        return cls(
            remote=remote,
            projects=projects,
            senders=senders or None,
            roots=roots or None,
            default_cwd=os.environ.get("DINT_JOB_CWD", "").strip(),
            default_policy=default or ("read-only" if remote else None),
            max_policy=ceiling or ("read-only" if remote else "full-access"),
        )

    def refuses(self, *, sender: str = "", project: str = "") -> str:
        """Why this sender may not command this machine at all; empty when they may."""
        if self.senders is None:
            if self.remote:
                return "DINT_JOB_SENDERS is not set; a remote Logbook needs a sender allowlist"
        elif sender.strip().lower() not in self.senders:
            return f"sender {sender or '(unknown)'} is not in DINT_JOB_SENDERS"
        project = project.strip().lstrip("@").lower()
        if project:
            if project not in self.projects:
                return f"project {project} is not in DINT_JOB_PROJECTS"
        elif self.remote:
            return "message names no project"
        return ""

    def check(self, job: dict[str, str], *, sender: str = "", project: str = "") -> Decision:
        if stopped():
            return Decision(False, "jobs are stopped on this machine (dint resume)")
        refusal = self.refuses(sender=sender, project=project)
        if refusal:
            return Decision(False, refusal)

        cwd = (job.get("cwd") or "").strip() or self.default_cwd
        if not cwd:
            return Decision(False, "job names no cwd and DINT_JOB_CWD is not set")
        if not os.path.isabs(cwd):
            return Decision(False, f"cwd must be an absolute path: {cwd}")
        cwd = _real(cwd)
        if not os.path.isdir(cwd):
            return Decision(False, f"cwd is not a folder on this machine: {cwd}")
        if self.roots is None:
            if self.remote:
                return Decision(False, "DINT_JOB_ROOTS is not set; a remote Logbook needs a folder allowlist")
        elif not any(_inside(cwd, root) for root in self.roots):
            return Decision(False, f"cwd is outside DINT_JOB_ROOTS: {cwd}")

        asked = (job.get("policy") or "").strip().lower() or self.default_policy
        if asked is None:
            # No mode asked for and none configured: the engine's own defaults, which
            # for some engines approve everything. Only reachable with a local Logbook.
            if self.max_policy != "full-access":
                asked = self.max_policy
        elif asked not in POLICIES:
            return Decision(False, f"unknown policy {asked}; use one of {', '.join(POLICIES)}")
        elif POLICIES.index(asked) > POLICIES.index(self.max_policy):
            return Decision(False, f"policy {asked} is above DINT_JOB_MAX_POLICY={self.max_policy}")
        return Decision(True, cwd=cwd, policy=asked)

    def problems(self) -> list[str]:
        """Why every job would be refused, for `dint serve` and `dint status`."""
        if not self.remote:
            return []
        out = []
        if self.senders is None:
            out.append("DINT_JOB_SENDERS is not set")
        if self.roots is None:
            out.append("DINT_JOB_ROOTS is not set")
        return out

    def describe(self) -> list[str]:
        return [
            f"logbook {'remote' if self.remote else 'local'}",
            f"senders {', '.join(sorted(self.senders)) if self.senders else ('NONE' if self.remote else 'any')}",
            f"roots {os.pathsep.join(self.roots) if self.roots else ('NONE' if self.remote else 'any')}",
            f"policy {self.default_policy or 'engine default'} (max {self.max_policy})",
        ]


def is_remote(logbook_url: str) -> bool:
    host = urlparse(logbook_url).hostname if logbook_url else None
    return bool(host) and host.lower() not in LOOPBACK_HOSTS


def project_of(content: str) -> str:
    """The @project a message is addressed to: its first @mention before any JSON."""
    for token in content.split():
        if token.startswith("{"):
            break
        if token.startswith("@") and len(token) > 1:
            return token[1:].lower()
    return ""


def stop_path() -> Path:
    return home_dir() / "STOP"


def stopped() -> bool:
    if os.environ.get("DINT_JOBS_STOPPED", "").strip().lower() in {"1", "true", "yes", "on"}:
        return True
    return stop_path().is_file()


def stop() -> Path:
    path = stop_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(time.strftime("%Y-%m-%dT%H:%M:%S%z") + "\n", encoding="utf-8")
    return path


def resume() -> bool:
    try:
        stop_path().unlink()
    except FileNotFoundError:
        return False
    return True


def _names(value: str) -> frozenset[str]:
    return frozenset(v.strip().lstrip("@").lower() for v in value.split(",") if v.strip())


def _policy_name(env: str) -> str | None:
    value = os.environ.get(env, "").strip().lower()
    if not value:
        return None
    if value not in POLICIES:
        raise ValueError(f"{env}={value}: use one of {', '.join(POLICIES)}")
    return value


def _real(path: str) -> str:
    return os.path.realpath(os.path.expanduser(path.strip()))


def _inside(path: str, root: str) -> bool:
    a, b = os.path.normcase(path), os.path.normcase(root)
    try:
        return os.path.commonpath([a, b]) == b
    except ValueError:  # different drives
        return False
