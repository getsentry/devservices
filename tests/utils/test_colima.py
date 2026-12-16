from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

import pytest

from devservices.exceptions import ColimaUnhealthyError
from devservices.utils.colima import ColimaTools
from devservices.utils.colima import DevenvColima
from devservices.utils.colima import HostProbe
from devservices.utils.colima import find_colima
from devservices.utils.colima import probe_host
from devservices.utils.colima import start_colima
from devservices.utils.docker import check_docker_daemon_running

# tests/conftest.py replaces shutil.which during each test.
REAL_WHICH = shutil.which

TOOLS = ColimaTools(colima="/t/colima", limactl="/t/limactl", docker="/t/docker")
IMAGE = "busybox:1.36.1-musl"
LIST_VMS = ["/t/colima", "list", "--json"]
STATUS = ["/t/colima", "status"]
CHECK_HEALTH = ["/t/docker", "--context=colima", "version"]
INSPECT_IMAGE = ["/t/docker", "--context=colima", "image", "inspect", IMAGE]
REACH_HOST = ["/t/docker", "--context=colima", "run"]
USE_CONTEXT = ["/t/docker", "context", "use", "colima"]
STOP = ["/t/colima", "stop", "--force"]
START_EXISTING = ["/t/colima", "start", "--verbose"]
DEFAULT_VM = {"name": "default", "status": "Stopped"}
PROBE = [INSPECT_IMAGE, REACH_HOST]


class FakeRun:
    """Records each subprocess.run argv and answers the queries colima.py makes.

    `healthy` answers the `docker --context=colima version` checks in order.
    `probe_codes` gives the exit codes of the host connectivity containers in
    order, which only run after a passing version check. Their argv is recorded
    as REACH_HOST.
    """

    def __init__(
        self,
        vms: list[dict[str, str]] | None = None,
        running: bool = False,
        healthy: list[bool] | None = None,
        probe_codes: list[int] | None = None,
    ) -> None:
        self.vms = vms or []
        self.running = running
        self.healthy = list(healthy or [])
        self.probe_codes = probe_codes
        self.calls: list[list[str]] = []
        self.envs: list[object] = []

    def __call__(self, args: list[str], **kwargs: object) -> mock.Mock:
        self.envs.append(kwargs.get("env"))
        if args[: len(REACH_HOST)] == REACH_HOST:
            self.calls.append(REACH_HOST)
            code = 0 if self.probe_codes is None else self.probe_codes.pop(0)
            return mock.Mock(returncode=code, stderr="")
        self.calls.append(list(args))
        if args == LIST_VMS:
            stdout = "".join(json.dumps(vm) + "\n" for vm in self.vms)
            return mock.Mock(returncode=0, stdout=stdout)
        if args == STATUS:
            return mock.Mock(returncode=0 if self.running else 1)
        if args == CHECK_HEALTH:
            return mock.Mock(returncode=0 if self.healthy.pop(0) else 1)
        return mock.Mock(returncode=0, stdout="", stderr="")


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("HOME", str(tmp_path))
    sysconf = {"SC_NPROCESSORS_ONLN": 10, "SC_PAGE_SIZE": 16384, "SC_PHYS_PAGES": 2**21}
    with mock.patch("devservices.utils.colima.os.sysconf", side_effect=sysconf.get):
        yield tmp_path


@pytest.fixture
def real_which(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", REAL_WHICH)


def _executables(directory: Path, *names: str) -> dict[str, str]:
    directory.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name in names:
        path = directory / name
        path.write_text("#!/bin/sh\n")
        path.chmod(0o755)
        paths[name] = str(path)
    return paths


DEVENV_BIN = ".local/share/sentry-devenv/bin"


@pytest.mark.usefixtures("real_which")
def test_find_colima_on_path_with_devenv_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    on_path = _executables(tmp_path / "bin", "colima", "limactl", "docker")
    _executables(home / DEVENV_BIN, "devenv", "colima", "limactl", "docker")
    monkeypatch.setenv(
        "PATH", os.pathsep.join([str(tmp_path / "bin"), str(home / DEVENV_BIN)])
    )
    assert find_colima() == ColimaTools(**on_path)


@pytest.mark.usefixtures("real_which")
def test_find_colima_devenv_bin_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    devenv = _executables(home / DEVENV_BIN, "devenv", "colima", "limactl", "docker")
    _executables(tmp_path / "bin", "colima")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    assert find_colima() == DevenvColima(devenv["devenv"])


@pytest.mark.usefixtures("real_which")
def test_find_colima_devenv_bin_on_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    devenv = _executables(home / DEVENV_BIN, "devenv", "colima", "limactl", "docker")
    monkeypatch.setenv("PATH", str(home / DEVENV_BIN))
    assert find_colima() == DevenvColima(devenv["devenv"])


@pytest.mark.usefixtures("real_which")
def test_find_colima_devenv_tools_without_devenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    tools = _executables(home / DEVENV_BIN, "colima", "limactl", "docker")
    monkeypatch.setenv("PATH", str(home / DEVENV_BIN))
    assert find_colima() == ColimaTools(**tools)


@pytest.mark.usefixtures("real_which")
@pytest.mark.parametrize("missing", ["colima", "limactl", "docker"])
def test_find_colima_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    names = [name for name in ("colima", "limactl", "docker") if name != missing]
    _executables(tmp_path / "bin", *names)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    assert find_colima() is None


def test_devenv_colima_env_puts_devenv_bin_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "/usr/bin")
    assert DevenvColima("/d/devenv").env()["PATH"] == os.pathsep.join(
        [str(tmp_path / DEVENV_BIN), "/usr/bin"]
    )


def test_colima_tools_env_puts_tool_dirs_first(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "/usr/bin")
    tools = ColimaTools(colima="/a/colima", limactl="/b/limactl", docker="/a/docker")
    assert tools.env()["PATH"] == os.pathsep.join(["/a", "/b", "/usr/bin"])


def test_start_colima_creates_vm(machine: Path) -> None:
    fake = FakeRun(vms=[{"name": "other", "status": "Stopped"}], healthy=[True])
    with mock.patch("subprocess.run", fake):
        start_colima(TOOLS)
    assert fake.calls == [
        STATUS,
        LIST_VMS,
        [
            "/t/colima",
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
        *PROBE,
    ]
    assert all(env == TOOLS.env() for env in fake.envs)


def test_start_colima_starts_stopped_vm() -> None:
    fake = FakeRun(vms=[DEFAULT_VM], healthy=[True])
    with mock.patch("subprocess.run", fake):
        start_colima(TOOLS)
    assert fake.calls == [
        STATUS,
        LIST_VMS,
        START_EXISTING,
        USE_CONTEXT,
        CHECK_HEALTH,
        *PROBE,
    ]


def test_start_colima_selects_context_of_healthy_vm() -> None:
    fake = FakeRun(vms=[DEFAULT_VM], running=True, healthy=[True])
    with mock.patch("subprocess.run", fake):
        start_colima(TOOLS)
    assert fake.calls == [STATUS, CHECK_HEALTH, *PROBE, USE_CONTEXT]


def test_start_colima_offline_skips_probe(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeRun(vms=[DEFAULT_VM], running=True, healthy=[True])
    with mock.patch("subprocess.run", fake):
        start_colima(TOOLS, offline=True)
    assert fake.calls == [STATUS, CHECK_HEALTH, USE_CONTEXT]
    assert "Skipping colima's host connectivity check" in capsys.readouterr().out


def test_start_colima_restarts_unhealthy_vm(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeRun(vms=[DEFAULT_VM], running=True, healthy=[False, True])
    with mock.patch("subprocess.run", fake):
        start_colima(TOOLS)
    assert fake.calls == [
        STATUS,
        CHECK_HEALTH,
        STOP,
        LIST_VMS,
        START_EXISTING,
        USE_CONTEXT,
        CHECK_HEALTH,
        *PROBE,
    ]
    assert "stopping it before a restart" in capsys.readouterr().out


def test_start_colima_recovers_with_one_restart(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeRun(vms=[DEFAULT_VM], healthy=[False, True])
    with mock.patch("subprocess.run", fake):
        start_colima(TOOLS)
    start = [LIST_VMS, START_EXISTING, USE_CONTEXT, CHECK_HEALTH]
    assert fake.calls == [STATUS, *start, STOP, *start, *PROBE]
    assert "attempting one recovery restart" in capsys.readouterr().out


def test_start_colima_restarts_when_container_cannot_reach_host() -> None:
    fake = FakeRun(
        vms=[DEFAULT_VM], running=True, healthy=[True, True], probe_codes=[1, 0]
    )
    with mock.patch("subprocess.run", fake):
        start_colima(TOOLS)
    start = [LIST_VMS, START_EXISTING, USE_CONTEXT, CHECK_HEALTH, *PROBE]
    assert fake.calls == [STATUS, CHECK_HEALTH, *PROBE, STOP, *start]


def test_start_colima_keeps_vm_when_probe_cannot_run(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeRun(vms=[DEFAULT_VM], running=True, healthy=[True], probe_codes=[125])
    with mock.patch("subprocess.run", fake):
        start_colima(TOOLS)
    assert fake.calls == [STATUS, CHECK_HEALTH, *PROBE, USE_CONTEXT]
    assert "the check container did not run" in capsys.readouterr().out


def test_start_colima_fails_when_restart_does_not_recover() -> None:
    fake = FakeRun(vms=[DEFAULT_VM], healthy=[False, False])
    with mock.patch("subprocess.run", fake), pytest.raises(ColimaUnhealthyError):
        start_colima(TOOLS)
    start = [LIST_VMS, START_EXISTING, USE_CONTEXT, CHECK_HEALTH]
    assert fake.calls == [STATUS, *start, STOP, *start]


def test_start_colima_rejects_unexpected_vm_list() -> None:
    with (
        mock.patch(
            "subprocess.run",
            side_effect=lambda args, **_: mock.Mock(returncode=1, stdout="[]\n"),
        ),
        pytest.raises(ValueError),
    ):
        start_colima(TOOLS)


def test_start_colima_surfaces_colima_failure() -> None:
    def run(args: list[str], **_kwargs: object) -> mock.Mock:
        if args == LIST_VMS:
            raise subprocess.CalledProcessError(1, args)
        return mock.Mock(returncode=1, stdout="")

    with (
        mock.patch("subprocess.run", side_effect=run),
        pytest.raises(subprocess.CalledProcessError),
    ):
        start_colima(TOOLS)


# A fake tool: it appends its argv to LOG, then exits with the code of the
# first RULES prefix that matches, or connects to the port in its last
# argument when the code is "connect".
FAKE_TOOL = """\
import json, socket, sys
args = sys.argv[1:]
with open(LOG, "a") as log:
    log.write(json.dumps([NAME, *args]) + "\\n")
for prefix, action in RULES:
    if args[: len(prefix)] == prefix:
        break
else:
    sys.exit(0)
if action != "connect":
    sys.exit(action)
port = int(args[-1].rsplit(" ", 1)[1])
with socket.create_connection(("127.0.0.1", port), timeout=5) as conn:
    conn.sendall(b"hi\\n")
    conn.settimeout(5)
    try:
        received = conn.recv(1)
    except ConnectionResetError:
        received = b""
    sys.exit(0 if received == b"" else 1)
"""


def _fake_tool(
    directory: Path, name: str, log: Path, rules: list[tuple[list[str], object]]
) -> str:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(
        f"#!{sys.executable}\n"
        f"LOG = {str(log)!r}\nNAME = {name!r}\nRULES = {rules!r}\n" + FAKE_TOOL
    )
    path.chmod(0o755)
    return str(path)


def _logged(log: Path) -> list[list[str]]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text().splitlines()]


def _probe_tools(tmp_path: Path, rules: list[tuple[list[str], object]]) -> ColimaTools:
    log = tmp_path / "log"
    docker = _fake_tool(tmp_path / "bin", "docker", log, rules)
    return ColimaTools(colima="/t/colima", limactl="/t/limactl", docker=docker)


INSPECT = ["--context=colima", "image", "inspect"]
PULL = ["--context=colima", "pull"]
RUN = ["--context=colima", "run"]


def test_probe_host_reached(tmp_path: Path) -> None:
    tools = _probe_tools(tmp_path, [(RUN, "connect")])
    assert probe_host(tools, offline=False) is HostProbe.REACHED
    inspect, run = _logged(tmp_path / "log")
    assert inspect == ["docker", *INSPECT, IMAGE]
    assert run[:6] == [
        "docker",
        "--context=colima",
        "run",
        "--rm",
        "--pull=never",
        "--add-host=host.docker.internal:host-gateway",
    ]


def test_probe_host_unreachable(tmp_path: Path) -> None:
    tools = _probe_tools(tmp_path, [(RUN, 1)])
    assert probe_host(tools, offline=False) is HostProbe.UNREACHABLE


@pytest.mark.parametrize("code", [125, 126, 127])
def test_probe_host_container_did_not_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], code: int
) -> None:
    tools = _probe_tools(tmp_path, [(RUN, code)])
    assert probe_host(tools, offline=False) is HostProbe.NOT_RUN
    assert "the check container did not run" in capsys.readouterr().out


def test_probe_host_pulls_missing_image(tmp_path: Path) -> None:
    tools = _probe_tools(tmp_path, [(INSPECT, 1), (RUN, "connect")])
    assert probe_host(tools, offline=False) is HostProbe.REACHED
    assert [call[1:3] for call in _logged(tmp_path / "log")] == [
        INSPECT[:2],
        PULL,
        RUN,
    ]


def test_probe_host_skips_when_pull_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tools = _probe_tools(tmp_path, [(INSPECT, 1), (PULL, 1)])
    assert probe_host(tools, offline=False) is HostProbe.NOT_RUN
    assert [call[1:3] for call in _logged(tmp_path / "log")] == [INSPECT[:2], PULL]
    assert f"could not pull {IMAGE}" in capsys.readouterr().out


def test_probe_host_skips_offline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tools = _probe_tools(tmp_path, [(RUN, "connect")])
    assert probe_host(tools, offline=True) is HostProbe.NOT_RUN
    assert _logged(tmp_path / "log") == []
    assert "while offline" in capsys.readouterr().out


@pytest.mark.usefixtures("real_which")
def test_start_colima_with_tools_on_a_path_without_mise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "log"
    bin_dir = tmp_path / "bin"
    _fake_tool(bin_dir, "colima", log, [])
    _fake_tool(bin_dir, "limactl", log, [])
    _fake_tool(bin_dir, "docker", log, [(RUN, "connect")])
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", str(bin_dir))
    assert shutil.which("mise") is None
    tools = find_colima()
    assert isinstance(tools, ColimaTools)
    start_colima(tools)
    assert [call[:3] for call in _logged(log)] == [
        ["colima", "status"],
        ["docker", "--context=colima", "version"],
        ["docker", *INSPECT[:2]],
        ["docker", *RUN],
        ["docker", "context", "use"],
    ]


FAKE_DEVENV = """\
import json, os, sys
with open(LOG, "a") as log:
    log.write(json.dumps({"argv": sys.argv[1:], "path": os.environ["PATH"]}) + "\\n")
"""


@pytest.mark.usefixtures("real_which")
def test_docker_down_with_devenv_bin_only_runs_devenv_colima_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    devenv_bin = home / DEVENV_BIN
    devenv_bin.mkdir(parents=True)
    log = tmp_path / "devenv-log"
    devenv = devenv_bin / "devenv"
    devenv.write_text(f"#!{sys.executable}\nLOG = {str(log)!r}\n" + FAKE_DEVENV)
    devenv.chmod(0o755)
    _executables(devenv_bin, "colima", "limactl")
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(empty))
    check_docker_daemon_running()
    (call,) = [json.loads(line) for line in log.read_text().splitlines()]
    assert call["argv"] == ["colima", "start"]
    assert call["path"].split(os.pathsep)[0] == str(devenv_bin)


@pytest.mark.usefixtures("real_which")
def test_docker_down_with_colima_on_path_starts_colima_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    devenv_log = tmp_path / "devenv-log"
    _fake_tool(home / DEVENV_BIN, "devenv", devenv_log, [])
    log = tmp_path / "log"
    bin_dir = tmp_path / "bin"
    _fake_tool(bin_dir, "colima", log, [])
    _fake_tool(bin_dir, "limactl", log, [])
    _fake_tool(bin_dir, "docker", log, [(["info"], 1), (RUN, "connect")])
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(bin_dir))
    check_docker_daemon_running()
    assert [call[:3] for call in _logged(log)] == [
        ["docker", "info"],
        ["colima", "status"],
        ["docker", "--context=colima", "version"],
        ["docker", *INSPECT[:2]],
        ["docker", *RUN],
        ["docker", "context", "use"],
    ]
    assert _logged(devenv_log) == []
