from __future__ import annotations

import enum
import json
import os
import shutil
import socket
import subprocess
import threading
from dataclasses import dataclass

from devservices.exceptions import ColimaUnhealthyError
from devservices.utils.console import Console

# getsentry/devenv installs colima, limactl, and docker here.
DEVENV_BIN_DIR = os.path.join("~", ".local", "share", "sentry-devenv", "bin")

_HOST_CHECK_IMAGE = "busybox:1.36.1-musl"
_NC_TIMEOUT_SECONDS = 3
_ACCEPT_POLL_SECONDS = 0.2
# `docker run` exits with these when it cannot run the container command.
_DOCKER_RUN_FAILURE_CODES = (125, 126, 127)

NO_COLIMA_MESSAGE = (
    "Docker is not running, and devservices found neither colima, limactl, and "
    "docker on PATH nor devenv. Start Docker, or install colima with "
    "getsentry/setup (https://github.com/getsentry/setup) or getsentry/devenv "
    "(https://github.com/getsentry/devenv)."
)


@dataclass(frozen=True)
class ColimaTools:
    """The colima, limactl, and docker executables that start and check colima."""

    colima: str
    limactl: str
    docker: str

    def env(self) -> dict[str, str]:
        """Return an environment whose PATH finds these tools first, as colima runs limactl and docker."""
        tool_dirs = dict.fromkeys(
            os.path.dirname(tool) for tool in (self.colima, self.limactl, self.docker)
        )
        return {
            **os.environ,
            "PATH": os.pathsep.join([*tool_dirs, os.environ.get("PATH", "")]),
        }


class HostProbe(enum.Enum):
    """The result of checking that a container in colima reaches the host."""

    REACHED = "reached"
    UNREACHABLE = "unreachable"
    # The probe container did not run, so the check says nothing about colima.
    NOT_RUN = "not-run"


@dataclass(frozen=True)
class DevenvColima:
    """getsentry/devenv, which starts, checks, and recovers its own colima."""

    devenv: str

    def env(self) -> dict[str, str]:
        """Return an environment whose PATH finds devenv's colima and docker first, as devenv looks them up on PATH."""
        devenv_bin_dir = os.path.expanduser(DEVENV_BIN_DIR)
        return {
            **os.environ,
            "PATH": os.pathsep.join([devenv_bin_dir, os.environ.get("PATH", "")]),
        }


def find_colima() -> ColimaTools | DevenvColima | None:
    """Find the colima to start.

    colima, limactl, and docker on PATH come first, unless that colima is
    devenv's. Otherwise devenv starts its colima, so a VM that devenv created
    starts with devenv's flags.
    """
    devenv_bin_dir = os.path.expanduser(DEVENV_BIN_DIR)
    colima = shutil.which("colima")
    limactl = shutil.which("limactl")
    docker = shutil.which("docker")
    tools = None
    if colima is not None and limactl is not None and docker is not None:
        tools = ColimaTools(colima=colima, limactl=limactl, docker=docker)
        if os.path.dirname(os.path.abspath(colima)) != devenv_bin_dir:
            return tools
    devenv = shutil.which("devenv") or shutil.which("devenv", path=devenv_bin_dir)
    if devenv is not None:
        return DevenvColima(devenv)
    return tools


def start_devenv_colima(devenv: DevenvColima) -> None:
    """Run `devenv colima start`, which starts colima, checks its health, and restarts it once if it is unhealthy.

    Raises subprocess.CalledProcessError when devenv fails.
    """
    subprocess.run([devenv.devenv, "colima", "start"], check=True, env=devenv.env())


def start_colima(tools: ColimaTools, offline: bool = False) -> None:
    """Start colima if it is down or unhealthy, and select its docker context.

    Raises subprocess.CalledProcessError when a command fails, and
    ColimaUnhealthyError when colima is unhealthy after one recovery restart.
    """
    console = Console()
    if _colima_running(tools):
        if _colima_healthy(tools, offline):
            _run(tools, tools.docker, "context", "use", "colima")
            return
        console.info("colima seems unhealthy, stopping it before a restart")
        _run(tools, tools.colima, "stop", "--force")

    _start_default_vm(tools)
    if _colima_healthy(tools, offline):
        return

    console.info("colima seems unhealthy, attempting one recovery restart")
    _run(tools, tools.colima, "stop", "--force")
    _start_default_vm(tools)
    if not _colima_healthy(tools, offline):
        raise ColimaUnhealthyError


def probe_host(tools: ColimaTools, offline: bool) -> HostProbe:
    """Check that a container in colima's Docker opens a TCP connection to the host.

    Ported from getsentry/devenv's check_docker_to_host_connectivity, which
    devenv's colima start runs.
    """
    console = Console()
    docker = (tools.docker, "--context=colima")
    if offline:
        console.warning("Skipping colima's host connectivity check while offline")
        return HostProbe.NOT_RUN
    image_present = (
        subprocess.run(
            [*docker, "image", "inspect", _HOST_CHECK_IMAGE],
            capture_output=True,
            check=False,
            env=tools.env(),
        ).returncode
        == 0
    )
    if not image_present:
        pull = subprocess.run(
            [*docker, "pull", _HOST_CHECK_IMAGE],
            capture_output=True,
            check=False,
            text=True,
            env=tools.env(),
        )
        if pull.returncode != 0:
            console.warning(
                f"Skipping colima's host connectivity check: could not pull "
                f"{_HOST_CHECK_IMAGE}: {pull.stderr.strip()}"
            )
            return HostProbe.NOT_RUN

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
                    "run",
                    "--rm",
                    "--pull=never",
                    "--add-host=host.docker.internal:host-gateway",
                    _HOST_CHECK_IMAGE,
                    "/bin/sh",
                    "-c",
                    f"/bin/echo hi | /bin/nc -w {_NC_TIMEOUT_SECONDS} host.docker.internal {port}",
                ],
                capture_output=True,
                check=False,
                text=True,
                env=tools.env(),
            )
        finally:
            done.set()
            listener.join()
    if result.returncode == 0:
        return HostProbe.REACHED
    if result.returncode in _DOCKER_RUN_FAILURE_CODES:
        console.warning(
            "Skipping colima's host connectivity check: the check container did "
            f"not run: {result.stderr.strip()}"
        )
        return HostProbe.NOT_RUN
    return HostProbe.UNREACHABLE


def _accept_until(server: socket.socket, done: threading.Event) -> None:
    while not done.is_set():
        try:
            conn, _ = server.accept()
        except TimeoutError:
            continue
        conn.close()


def _start_default_vm(tools: ColimaTools) -> None:
    if _default_vm_exists(tools):
        # colima start saves its flags to the VM's config, so flags would
        # overwrite settings changed since, such as with colima start --edit.
        _run(tools, tools.colima, "start", "--verbose")
    else:
        _run(tools, tools.colima, "start", "--verbose", *_new_vm_args())
    _run(tools, tools.docker, "context", "use", "colima")


def _default_vm_exists(tools: ColimaTools) -> bool:
    result = subprocess.run(
        [tools.colima, "list", "--json"],
        capture_output=True,
        text=True,
        check=True,
        env=tools.env(),
    )
    for line in result.stdout.splitlines():
        instance: object = json.loads(line)
        if not isinstance(instance, dict):
            raise ValueError(f"Unexpected `colima list --json` output: {line}")
        if instance.get("name") == "default":
            return True
    return False


def _colima_running(tools: ColimaTools) -> bool:
    result = subprocess.run(
        [tools.colima, "status"],
        capture_output=True,
        check=False,
        text=True,
        env=tools.env(),
    )
    return result.returncode == 0


def _colima_healthy(tools: ColimaTools, offline: bool) -> bool:
    result = subprocess.run(
        [tools.docker, "--context=colima", "version"],
        capture_output=True,
        check=False,
        text=True,
        env=tools.env(),
    )
    if result.returncode != 0:
        return False
    return probe_host(tools, offline) is not HostProbe.UNREACHABLE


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


def _run(tools: ColimaTools, *command: str) -> None:
    subprocess.run(command, check=True, env=tools.env())
