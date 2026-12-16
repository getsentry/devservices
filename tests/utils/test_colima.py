from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import pytest

from devservices.exceptions import ColimaUnhealthyError
from devservices.utils.colima import DevenvColima
from devservices.utils.colima import MiseColima
from devservices.utils.colima import container_reaches_host
from devservices.utils.colima import find_colima_source
from devservices.utils.colima import start_colima

MISE = "/opt/mise/bin/mise"
LIST_VMS = [MISE, "exec", "--", "colima", "list", "--json"]
STATUS = [MISE, "exec", "--", "colima", "status"]
CHECK_HEALTH = [MISE, "exec", "--", "docker", "--context=colima", "version"]
REACH_HOST = [MISE, "exec", "--", "docker", "--context=colima", "run"]
USE_CONTEXT = [MISE, "exec", "--", "docker", "context", "use", "colima"]
STOP = [MISE, "exec", "--", "colima", "stop", "--force"]
START_EXISTING = [MISE, "exec", "--", "colima", "start", "--verbose"]
DEFAULT_VM = {"name": "default", "status": "Stopped"}


class FakeRun:
    """Records each subprocess.run argv and answers the queries colima.py makes.

    `healthy` answers the `docker --context=colima version` checks in order.
    `reaches_host` answers the host connectivity checks in order, which only
    run after a passing version check. Their argv is recorded as REACH_HOST.
    """

    def __init__(
        self,
        mise_which_colima: bool = False,
        vms: list[dict[str, str]] | None = None,
        running: bool = False,
        healthy: list[bool] | None = None,
        reaches_host: list[bool] | None = None,
    ) -> None:
        self.mise_which_colima = mise_which_colima
        self.vms = vms or []
        self.running = running
        self.healthy = list(healthy or [])
        self.reaches_host = reaches_host
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str], **_kwargs: object) -> mock.Mock:
        if args[: len(REACH_HOST)] == REACH_HOST:
            self.calls.append(REACH_HOST)
            reaches = True if self.reaches_host is None else self.reaches_host.pop(0)
            return mock.Mock(returncode=0 if reaches else 1)
        self.calls.append(args)
        if args[1:] == ["which", "colima"]:
            return mock.Mock(returncode=0 if self.mise_which_colima else 1)
        if args == LIST_VMS:
            stdout = "".join(json.dumps(vm) + "\n" for vm in self.vms)
            return mock.Mock(returncode=0, stdout=stdout)
        if args == STATUS:
            return mock.Mock(returncode=0 if self.running else 1)
        if args == CHECK_HEALTH:
            return mock.Mock(returncode=0 if self.healthy.pop(0) else 1)
        return mock.Mock(returncode=0, stdout="")


@contextmanager
def which(tools: dict[str, str]) -> Iterator[None]:
    with mock.patch("devservices.utils.colima.shutil.which", side_effect=tools.get):
        yield


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("HOME", str(tmp_path))
    sysconf = {"SC_NPROCESSORS_ONLN": 10, "SC_PAGE_SIZE": 16384, "SC_PHYS_PAGES": 2**21}
    with mock.patch("devservices.utils.colima.os.sysconf", side_effect=sysconf.get):
        yield tmp_path


def test_find_colima_source_prefers_mise_which() -> None:
    fake = FakeRun(mise_which_colima=True)
    with (
        mock.patch("subprocess.run", fake),
        which({"mise": MISE, "devenv": "/devenv"}),
    ):
        assert find_colima_source() == MiseColima(MISE)
    assert fake.calls == [[MISE, "which", "colima"]]


def test_find_colima_source_uses_mise_shim_on_path(tmp_path: Path) -> None:
    mise = tmp_path / "bin" / "mise"
    mise.parent.mkdir()
    mise.touch()
    shim = tmp_path / "shims" / "colima"
    shim.parent.mkdir()
    shim.symlink_to(mise)
    fake = FakeRun()
    with (
        mock.patch("subprocess.run", fake),
        which({"colima": str(shim), "devenv": "/devenv"}),
    ):
        assert find_colima_source() == MiseColima(str(mise.resolve()))


def test_find_colima_source_falls_back_to_devenv(tmp_path: Path) -> None:
    devenv_colima = tmp_path / "colima"
    devenv_colima.write_text("#!/bin/sh\n")
    fake = FakeRun(mise_which_colima=False)
    with (
        mock.patch("subprocess.run", fake),
        which({"mise": MISE, "colima": str(devenv_colima), "devenv": "/devenv"}),
    ):
        assert find_colima_source() == DevenvColima()


def test_find_colima_source_none() -> None:
    fake = FakeRun(mise_which_colima=False)
    with mock.patch("subprocess.run", fake), which({"mise": MISE}):
        assert find_colima_source() is None


def test_start_colima_devenv() -> None:
    fake = FakeRun()
    with mock.patch("subprocess.run", fake):
        start_colima(DevenvColima())
    assert fake.calls == [["devenv", "colima", "start"]]


def test_start_colima_mise_creates_vm(machine: Path) -> None:
    fake = FakeRun(vms=[{"name": "other", "status": "Stopped"}], healthy=[True])
    with mock.patch("subprocess.run", fake):
        start_colima(MiseColima(MISE))
    assert fake.calls == [
        STATUS,
        LIST_VMS,
        [
            MISE,
            "exec",
            "--",
            "colima",
            "start",
            "--verbose",
            "--cpus",
            "5",
            "--memory",
            "16",
            "--disk",
            "512",
            "--dns",
            "8.8.8.8",
            "--dns",
            "1.1.1.1",
            "--mount",
            f"/var/folders:w,/private/tmp/colima:w,{machine}:w,/tmp/sentry-profiles:w",
            "--vm-type",
            "vz",
            "--mount-type",
            "virtiofs",
        ],
        USE_CONTEXT,
        CHECK_HEALTH,
        REACH_HOST,
    ]


def test_start_colima_mise_starts_stopped_vm() -> None:
    fake = FakeRun(vms=[DEFAULT_VM], healthy=[True])
    with mock.patch("subprocess.run", fake):
        start_colima(MiseColima(MISE))
    assert fake.calls == [
        STATUS,
        LIST_VMS,
        START_EXISTING,
        USE_CONTEXT,
        CHECK_HEALTH,
        REACH_HOST,
    ]


def test_start_colima_mise_selects_context_of_healthy_vm() -> None:
    fake = FakeRun(vms=[DEFAULT_VM], running=True, healthy=[True])
    with mock.patch("subprocess.run", fake):
        start_colima(MiseColima(MISE))
    assert fake.calls == [STATUS, CHECK_HEALTH, REACH_HOST, USE_CONTEXT]


def test_start_colima_mise_restarts_unhealthy_vm(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeRun(vms=[DEFAULT_VM], running=True, healthy=[False, True])
    with mock.patch("subprocess.run", fake):
        start_colima(MiseColima(MISE))
    assert fake.calls == [
        STATUS,
        CHECK_HEALTH,
        STOP,
        LIST_VMS,
        START_EXISTING,
        USE_CONTEXT,
        CHECK_HEALTH,
        REACH_HOST,
    ]
    assert "stopping it before a restart" in capsys.readouterr().out


def test_start_colima_mise_recovers_with_one_restart(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeRun(vms=[DEFAULT_VM], healthy=[False, True])
    with mock.patch("subprocess.run", fake):
        start_colima(MiseColima(MISE))
    start = [LIST_VMS, START_EXISTING, USE_CONTEXT, CHECK_HEALTH]
    assert fake.calls == [STATUS, *start, STOP, *start, REACH_HOST]
    assert "attempting one recovery restart" in capsys.readouterr().out


def test_start_colima_mise_restarts_when_container_cannot_reach_host() -> None:
    fake = FakeRun(vms=[DEFAULT_VM], healthy=[True, True], reaches_host=[False, True])
    with mock.patch("subprocess.run", fake):
        start_colima(MiseColima(MISE))
    start = [LIST_VMS, START_EXISTING, USE_CONTEXT, CHECK_HEALTH, REACH_HOST]
    assert fake.calls == [STATUS, *start, STOP, *start]


def test_start_colima_mise_fails_when_restart_does_not_recover() -> None:
    fake = FakeRun(vms=[DEFAULT_VM], healthy=[False, False])
    with mock.patch("subprocess.run", fake), pytest.raises(ColimaUnhealthyError):
        start_colima(MiseColima(MISE))
    start = [LIST_VMS, START_EXISTING, USE_CONTEXT, CHECK_HEALTH]
    assert fake.calls == [STATUS, *start, STOP, *start]


def test_start_colima_mise_rejects_unexpected_vm_list() -> None:
    with (
        mock.patch(
            "subprocess.run",
            side_effect=lambda args, **_: mock.Mock(returncode=1, stdout="[]\n"),
        ),
        pytest.raises(ValueError),
    ):
        start_colima(MiseColima(MISE))


def test_start_colima_mise_surfaces_colima_failure() -> None:
    def run(args: list[str], **_kwargs: object) -> mock.Mock:
        if args == LIST_VMS:
            raise subprocess.CalledProcessError(1, args)
        return mock.Mock(returncode=1, stdout="")

    with (
        mock.patch("subprocess.run", side_effect=run),
        pytest.raises(subprocess.CalledProcessError),
    ):
        start_colima(MiseColima(MISE))


CONNECTING_DOCKER = """\
import socket, sys
port = int(sys.argv[-1].rsplit(" ", 1)[1])
with socket.create_connection(("127.0.0.1", port), timeout=5) as conn:
    conn.sendall(b"hi\\n")
    conn.settimeout(5)
    try:
        received = conn.recv(1)
    except ConnectionResetError:
        received = b""
    sys.exit(0 if received == b"" else 1)
"""

FAILING_DOCKER = "import sys; sys.exit(125)\n"


def _fake_docker(tmp_path: Path, source: str) -> tuple[Path, Path]:
    """Write a docker executable that logs its argv, then runs source."""
    log = tmp_path / "argv"
    script = tmp_path / "docker"
    script.write_text(
        f"#!{sys.executable}\n"
        f"import sys; open({str(log)!r}, 'w').write('\\0'.join(sys.argv[1:]))\n"
        + source
    )
    script.chmod(0o755)
    return script, log


def test_container_reaches_host(tmp_path: Path) -> None:
    docker, log = _fake_docker(tmp_path, CONNECTING_DOCKER)
    assert container_reaches_host([str(docker)])
    assert log.read_text().split("\0")[:5] == [
        "--context=colima",
        "run",
        "--rm",
        "--add-host=host.docker.internal:host-gateway",
        "busybox:1.36.1-musl",
    ]


def test_container_cannot_reach_host(tmp_path: Path) -> None:
    docker, _ = _fake_docker(tmp_path, FAILING_DOCKER)
    assert not container_reaches_host([str(docker)])
