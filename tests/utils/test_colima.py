from __future__ import annotations

import json
import socket
import subprocess
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

import pytest

from devservices.utils.colima import ColimaSource
from devservices.utils.colima import find_colima_source
from devservices.utils.colima import start_colima

MISE_LS = ["mise", "ls", "--current", "--json", "colima"]
MISE_ENV = ["mise", "env", "--json"]
PINNED_COLIMA = [{"version": "0.10.3", "installed": False}]


class FakeRun:
    """Records each subprocess.run argv and answers mise queries with canned JSON."""

    def __init__(
        self,
        mise_ls: list[dict[str, object]] | None = None,
        mise_env: dict[str, str] | None = None,
    ) -> None:
        self.mise_ls = mise_ls
        self.mise_env = mise_env or {}
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str], **_kwargs: object) -> mock.Mock:
        self.calls.append(args)
        if args == MISE_LS:
            if self.mise_ls is None:
                raise FileNotFoundError("mise")
            return mock.Mock(stdout=json.dumps(self.mise_ls))
        if args == MISE_ENV:
            return mock.Mock(stdout=json.dumps(self.mise_env))
        return mock.Mock(stdout="")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("COLIMA_HOME", raising=False)
    return tmp_path


@pytest.fixture
def machine() -> Iterator[None]:
    sysconf = {"SC_NPROCESSORS_ONLN": 10, "SC_PAGE_SIZE": 16384, "SC_PHYS_PAGES": 2**21}
    with mock.patch("devservices.utils.colima.os.sysconf", side_effect=sysconf.get):
        yield


def test_find_colima_source_prefers_mise_pin() -> None:
    fake = FakeRun(mise_ls=PINNED_COLIMA)
    with (
        mock.patch("subprocess.run", fake),
        mock.patch("devservices.utils.colima.shutil.which", return_value="/devenv"),
    ):
        assert find_colima_source() is ColimaSource.MISE


def test_find_colima_source_falls_back_to_devenv_without_mise() -> None:
    fake = FakeRun(mise_ls=None)
    with (
        mock.patch("subprocess.run", fake),
        mock.patch("devservices.utils.colima.shutil.which", return_value="/devenv"),
    ):
        assert find_colima_source() is ColimaSource.DEVENV


def test_find_colima_source_falls_back_to_devenv_without_mise_pin() -> None:
    fake = FakeRun(mise_ls=[])
    with (
        mock.patch("subprocess.run", fake),
        mock.patch("devservices.utils.colima.shutil.which", return_value="/devenv"),
    ):
        assert find_colima_source() is ColimaSource.DEVENV


def test_find_colima_source_none() -> None:
    fake = FakeRun(mise_ls=[])
    with (
        mock.patch("subprocess.run", fake),
        mock.patch("devservices.utils.colima.shutil.which", return_value=None),
    ):
        assert find_colima_source() is None


def test_find_colima_source_surfaces_mise_errors() -> None:
    with (
        mock.patch(
            "subprocess.run", side_effect=subprocess.CalledProcessError(1, MISE_LS)
        ),
        pytest.raises(subprocess.CalledProcessError),
    ):
        find_colima_source()


def test_start_colima_devenv() -> None:
    fake = FakeRun()
    with mock.patch("subprocess.run", fake):
        start_colima(ColimaSource.DEVENV)
    assert fake.calls == [["devenv", "colima", "start"]]


def test_start_colima_mise_creates_vm(home: Path, machine: None) -> None:
    colima_home = home / "colima-home"
    fake = FakeRun(mise_env={"COLIMA_HOME": str(colima_home)})
    with mock.patch("subprocess.run", fake):
        start_colima(ColimaSource.MISE)
    assert fake.calls == [
        MISE_ENV,
        [
            "mise",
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
            f"/var/folders:w,/private/tmp/colima:w,{home}:w,/tmp/sentry-profiles:w",
            "--vm-type",
            "vz",
            "--mount-type",
            "virtiofs",
        ],
        ["mise", "exec", "--", "docker", "context", "use", "colima"],
    ]


def test_start_colima_mise_restarts_existing_vm(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    colima_home = home / ".colima"
    (colima_home / "_lima" / "colima").mkdir(parents=True)
    (colima_home / "default").mkdir()
    # A relative path keeps the socket address under the AF_UNIX length limit.
    monkeypatch.chdir(colima_home / "default")
    sock = socket.socket(socket.AF_UNIX)
    sock.bind("docker.sock")
    fake = FakeRun()
    try:
        with mock.patch("subprocess.run", fake):
            start_colima(ColimaSource.MISE)
    finally:
        sock.close()
    assert fake.calls == [
        MISE_ENV,
        ["mise", "exec", "--", "colima", "stop", "--force"],
        ["mise", "exec", "--", "colima", "start", "--verbose"],
        ["mise", "exec", "--", "docker", "context", "use", "colima"],
    ]
    assert "colima seems unhealthy" in capsys.readouterr().out


def test_start_colima_mise_uses_inherited_colima_home(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    colima_home = home / "inherited"
    (colima_home / "_lima" / "colima").mkdir(parents=True)
    monkeypatch.setenv("COLIMA_HOME", str(colima_home))
    fake = FakeRun()
    with mock.patch("subprocess.run", fake):
        start_colima(ColimaSource.MISE)
    assert ["mise", "exec", "--", "colima", "start", "--verbose"] in fake.calls
