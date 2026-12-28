"""Docker control scoped to the webhook-lab compose project, and nothing else.

Every mutating call checks the container's compose-project label before acting.
Names are never used for scoping: ``webhook_api``, ``webhook_postgres`` and
``webhook_migrate`` carry no ``webhook-lab`` name prefix, so a prefix filter
would be both unsafe (it could match a stranger) and incomplete (it would miss
the api and the database).
"""

from __future__ import annotations

import subprocess
import time

PROJECT = "webhook-lab"
PROJECT_LABEL = "com.docker.compose.project"
SERVICE_LABEL = "com.docker.compose.service"


class LabError(RuntimeError):
    """Something about the lab is not as this module requires."""


def _docker(*args: str, timeout: float = 60.0, check: bool = True) -> str:
    result = subprocess.run(
        ["docker", *args], capture_output=True, text=True, timeout=timeout
    )
    if check and result.returncode != 0:
        raise LabError(f"docker {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def containers(service: str | None = None, *, running_only: bool = False) -> list[str]:
    """Names of webhook-lab containers, optionally one compose service only."""
    args = ["ps", "--filter", f"label={PROJECT_LABEL}={PROJECT}"]
    if not running_only:
        args.insert(1, "-a")
    if service:
        args += ["--filter", f"label={SERVICE_LABEL}={service}"]
    args += ["--format", "{{.Names}}"]
    return sorted(name for name in _docker(*args).split() if name)


def project_label_of(name: str) -> str:
    fmt = "{{index .Config.Labels " + f'"{PROJECT_LABEL}"' + "}}"
    return _docker("inspect", name, "--format", fmt).strip()


def require_in_project(name: str) -> None:
    """Refuse to act on anything outside webhook-lab."""
    label = project_label_of(name)
    if label != PROJECT:
        raise LabError(
            f"{name!r} belongs to compose project {label!r}, not {PROJECT!r}. Refusing."
        )


def require_project_present() -> None:
    """The stack must be up before anything here runs."""
    found = containers(running_only=True)
    if not found:
        raise LabError(
            f"no running containers carry {PROJECT_LABEL}={PROJECT}. Start the lab first."
        )


def is_running(name: str) -> bool:
    out = _docker("inspect", name, "--format", "{{.State.Running}}", check=False)
    return out.strip() == "true"


def kill(name: str) -> None:
    """SIGKILL, as asked: a worker that dies without cleaning up after itself."""
    require_in_project(name)
    _docker("kill", name)


def start(name: str) -> None:
    require_in_project(name)
    _docker("start", name)


def wait_running(name: str, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if is_running(name):
            return
        time.sleep(0.5)
    raise LabError(f"{name} did not come back up within {timeout:.0f}s")


def logs_between(service: str, since: float, until: float) -> list[str]:
    """Raw log lines for one compose service across a time range.

    Only the service named is read. The receiver is never a valid argument here
    in practice, because callers pass api and worker only — but the scoping is
    by compose service, so nothing else can be reached by accident.
    """
    lines: list[str] = []
    for name in containers(service):
        out = _docker(
            "logs",
            "--since",
            f"{since:.0f}",
            "--until",
            f"{until:.0f}",
            name,
            check=False,
        )
        lines.extend(line for line in out.splitlines() if line.strip())
    return lines


def service_of(name: str) -> str:
    fmt = "{{index .Config.Labels " + f'"{SERVICE_LABEL}"' + "}}"
    return _docker("inspect", name, "--format", fmt).strip()


def env_value(name: str, key: str) -> str:
    """Read one environment variable from a container. Used for the receiver's
    signing secret, which is required to make deliveries verify — and which is
    never written anywhere."""
    require_in_project(name)
    out = _docker("inspect", name, "--format", "{{range .Config.Env}}{{println .}}{{end}}")
    for line in out.splitlines():
        if line.startswith(f"{key}="):
            return line[len(key) + 1 :]
    raise LabError(f"{name} has no {key} in its environment")
