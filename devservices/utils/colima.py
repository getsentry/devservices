from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TypeAlias

from devservices.exceptions import ColimaUnhealthyError
from devservices.utils.console import Console

_HOST_CHECK_IMAGE = "busybox:1.36.1-musl"
_NC_TIMEOUT_SECONDS = 3
_ACCEPT_POLL_SECONDS = 0.2

NO_COLIMA_MESSAGE = (
    "Docker is not running, and devservices found no colima to start. "
    "Start Docker, install colima with mise (https://github.com/getsentry/setup), "
    "or install devenv (https://github.com/getsentry/devenv)."
)


@dataclass(frozen=True)
class MiseColima:
    """A colima that mise resolves, run through the mise executable at this path."""

    mise: str


@dataclass(frozen=True)
class DevenvColima:
    """devenv's global colima."""


ColimaSource: TypeAlias = MiseColima | DevenvColima


def find_colima_source() -> ColimaSource | None:
    """Prefer a colima that mise resolves, such as getsentry/setup's global one, then devenv's."""
    mise = _mise_resolving_colima()
    if mise is not None:
        return MiseColima(mise)
    if shutil.which("devenv") is not None:
        return DevenvColima()
    return None


def start_colima(source: ColimaSource) -> None:
    """Start colima and select its docker context.

    Raises subprocess.CalledProcessError when a command fails, and
    ColimaUnhealthyError when colima is unhealthy after one recovery restart.
    """
    if isinstance(source, DevenvColima):
        subprocess.run(["devenv", "colima", "start"], check=True)
        return

    console = Console()
    mise = source.mise
    if _colima_running(mise):
        if _colima_healthy(mise):
            _mise_exec(mise, "docker", "context", "use", "colima")
            return
        console.info("colima seems unhealthy, stopping it before a restart")
        _mise_exec(mise, "colima", "stop", "--force")

    _start_default_vm(mise)
    if _colima_healthy(mise):
        return

    console.info("colima seems unhealthy, attempting one recovery restart")
    _mise_exec(mise, "colima", "stop", "--force")
    _start_default_vm(mise)
    if not _colima_healthy(mise):
        raise ColimaUnhealthyError


def _mise_resolving_colima() -> str | None:
    mise = shutil.which("mise")
    if mise is not None:
        result = subprocess.run(
            [mise, "which", "colima"], capture_output=True, text=True
        )
        if result.returncode == 0:
            return mise
    # A mise shim is a link to the mise executable.
    colima = shutil.which("colima")
    if colima is not None:
        target = os.path.realpath(colima)
        if os.path.basename(target) == "mise":
            return target
    return None


def _start_default_vm(mise: str) -> None:
    if _default_vm_exists(mise):
        # colima start saves its flags to the VM's config, so flags would
        # overwrite settings changed since, such as with colima start --edit.
        _mise_exec(mise, "colima", "start", "--verbose")
    else:
        _mise_exec(mise, "colima", "start", "--verbose", *_new_vm_args())
    _mise_exec(mise, "docker", "context", "use", "colima")


def _default_vm_exists(mise: str) -> bool:
    result = subprocess.run(
        [mise, "exec", "--", "colima", "list", "--json"],
        capture_output=True,
        text=True,
        check=True,
    )
    for line in result.stdout.splitlines():
        instance: object = json.loads(line)
        if not isinstance(instance, dict):
            raise ValueError(f"Unexpected `colima list --json` output: {line}")
        if instance.get("name") == "default":
            return True
    return False


def _colima_running(mise: str) -> bool:
    result = subprocess.run(
        [mise, "exec", "--", "colima", "status"], capture_output=True, text=True
    )
    return result.returncode == 0


def _colima_healthy(mise: str) -> bool:
    docker = (mise, "exec", "--", "docker")
    result = subprocess.run(
        [*docker, "--context=colima", "version"],
        capture_output=True,
        text=True,
    )
    return result.returncode == 0 and container_reaches_host(docker)


def container_reaches_host(docker: Sequence[str]) -> bool:
    """Return whether a container in colima's Docker can open a TCP connection to the host.

    Ported from getsentry/devenv's check_docker_to_host_connectivity, which
    devenv's colima start runs. `docker` is the command that runs docker.
    """
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(_ACCEPT_POLL_SECONDS)
        port = server.getsockname()[1]
        done = threading.Event()
        listener = threading.Thread(target=_accept_until, args=(server, done))
        listener.start()
        try:
            result = subprocess.run(
                [
                    *docker,
                    # Pinned so the result does not depend on the current context.
                    "--context=colima",
                    "run",
                    "--rm",
                    "--add-host=host.docker.internal:host-gateway",
                    _HOST_CHECK_IMAGE,
                    "/bin/sh",
                    "-c",
                    f"/bin/echo hi | /bin/nc -w {_NC_TIMEOUT_SECONDS} host.docker.internal {port}",
                ],
                capture_output=True,
                text=True,
            )
        finally:
            done.set()
            listener.join()
    return result.returncode == 0


def _accept_until(server: socket.socket, done: threading.Event) -> None:
    while not done.is_set():
        try:
            conn, _ = server.accept()
        except TimeoutError:
            continue
        conn.close()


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


def _mise_exec(mise: str, *command: str) -> None:
    subprocess.run([mise, "exec", "--", *command], check=True)
