from __future__ import annotations

import json
import os
import shutil
import subprocess
from enum import Enum
from pathlib import Path

from devservices.utils.console import Console

NO_COLIMA_MESSAGE = (
    "Docker is not running, and devservices found no colima to start. "
    "Start Docker, pin colima in this repository's mise.toml, "
    "or install devenv: https://github.com/getsentry/devenv"
)


class ColimaSource(Enum):
    MISE = "mise"
    DEVENV = "devenv"


def find_colima_source() -> ColimaSource | None:
    """Prefer the colima that the current directory's mise config pins, then devenv's global colima."""
    if _mise_pins_colima():
        return ColimaSource.MISE
    if shutil.which("devenv") is not None:
        return ColimaSource.DEVENV
    return None


def start_colima(source: ColimaSource) -> None:
    """Start colima and select its docker context. Raises subprocess.CalledProcessError on failure."""
    if source is ColimaSource.DEVENV:
        subprocess.run(["devenv", "colima", "start"], check=True)
        return

    # Keep the decisions and arguments the same as getsentry/sentry mise-tasks/setup/colima.
    console = Console()
    colima_home = Path(_colima_home())
    if (colima_home / "default" / "docker.sock").is_socket():
        console.info("colima seems unhealthy, stopping it before a restart")
        _mise_exec("colima", "stop", "--force")
    if (colima_home / "_lima" / "colima").is_dir():
        _mise_exec("colima", "start", "--verbose")
    else:
        _mise_exec("colima", "start", "--verbose", *_new_vm_args())
    _mise_exec("docker", "context", "use", "colima")


def _mise_pins_colima() -> bool:
    # `mise which colima` fails until colima is installed. `mise ls --current`
    # also lists a pinned colima that `mise exec` has not installed yet.
    try:
        result = subprocess.run(
            ["mise", "ls", "--current", "--json", "colima"],
            capture_output=True,
            text=True,
            check=True,
        )
    except FileNotFoundError:
        return False
    tools: object = json.loads(result.stdout)
    if not isinstance(tools, list):
        raise ValueError(f"Unexpected `mise ls --json` output: {result.stdout}")
    return bool(tools)


def _colima_home() -> str:
    result = subprocess.run(
        ["mise", "env", "--json"], capture_output=True, text=True, check=True
    )
    mise_env: object = json.loads(result.stdout)
    if not isinstance(mise_env, dict):
        raise ValueError(f"Unexpected `mise env --json` output: {result.stdout}")
    colima_home = mise_env.get("COLIMA_HOME") or os.environ.get("COLIMA_HOME")
    if isinstance(colima_home, str) and colima_home:
        return colima_home
    return os.path.expanduser("~/.colima")


def _new_vm_args() -> list[str]:
    cpus = os.sysconf("SC_NPROCESSORS_ONLN")
    memsize = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    home = os.path.expanduser("~")
    return [
        "--cpus",
        str(cpus // 2),
        "--memory",
        str(memsize // (2 * 1024**3)),
        "--disk",
        "512",
        "--dns",
        "8.8.8.8",
        "--dns",
        "1.1.1.1",
        "--mount",
        f"/var/folders:w,/private/tmp/colima:w,{home}:w,/tmp/sentry-profiles:w",
        "--vm-type",
        "vz",
        "--mount-type",
        "virtiofs",
    ]


def _mise_exec(*command: str) -> None:
    subprocess.run(["mise", "exec", "--", *command], check=True)
