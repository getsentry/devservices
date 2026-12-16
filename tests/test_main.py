from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

import pytest
from sentry_sdk.types import Event
from sentry_sdk.types import Hint

from devservices.constants import DEPENDENCY_CONFIG_VERSION
from devservices.exceptions import ConfigNotFoundError
from devservices.exceptions import DockerComposeError
from devservices.exceptions import DockerDaemonNotRunningError
from testing.utils import create_config_file

FAKE_TOOL = """#!/bin/sh
echo "${0##*/} $*" >> "$TOOL_LOG"
if [ "$1 $2" = "compose version" ]; then
    echo 2.30.0
fi
"""


class CliRun(NamedTuple):
    returncode: int
    stdout: str
    stderr: str
    tool_calls: list[str]


def run_devservices(tmp_path: Path, *argv: str) -> CliRun:
    """Run the CLI in tmp_path/work with HOME=tmp_path and fake docker, colima, limactl and devenv on PATH."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("docker", "colima", "limactl", "devenv"):
        path = bin_dir / tool
        path.write_text(FAKE_TOOL)
        path.chmod(0o755)
    tool_log = tmp_path / "tools.log"
    workdir = tmp_path / "work"
    workdir.mkdir(exist_ok=True)
    result = subprocess.run(
        [sys.executable, "-m", "devservices.main", *argv],
        cwd=workdir,
        env={
            "PATH": str(bin_dir),
            "HOME": str(tmp_path),
            "TOOL_LOG": str(tool_log),
            "DEVSERVICES_DISABLE_SENTRY": "1",
            "PYTHONPATH": os.pathsep.join(sys.path),
        },
        capture_output=True,
        check=False,
        text=True,
    )
    calls = tool_log.read_text().splitlines() if tool_log.exists() else []
    return CliRun(result.returncode, result.stdout, result.stderr, calls)


@pytest.mark.parametrize("argv", [["--version"], ["--help"], []])
def test_no_docker_for_version_or_help(tmp_path: Path, argv: list[str]) -> None:
    run = run_devservices(tmp_path, *argv)
    assert run.returncode == 0
    assert run.tool_calls == []


def test_up_checks_docker(tmp_path: Path) -> None:
    run = run_devservices(tmp_path, "up")
    assert run.tool_calls[:2] == ["docker info", "docker compose version --short"]


def remote_dependency_config(
    service_name: str, remote_service_name: str
) -> dict[str, object]:
    """Return a service config whose default mode depends on one remote service."""
    return {
        "x-sentry-service-config": {
            "version": 0.1,
            "service_name": service_name,
            "dependencies": {
                remote_service_name: {
                    "description": remote_service_name,
                    "remote": {
                        "repo_name": remote_service_name,
                        "repo_link": f"https://github.com/getsentry/{remote_service_name}",
                        "branch": "main",
                    },
                },
            },
            "modes": {"default": [remote_service_name]},
        },
    }


def test_up_reports_dependency_cycle(tmp_path: Path) -> None:
    cache_dir = (
        tmp_path
        / ".cache"
        / "sentry-devservices"
        / "dependencies"
        / DEPENDENCY_CONFIG_VERSION
    )
    create_config_file(
        tmp_path / "work", remote_dependency_config("service-a", "service-b")
    )
    create_config_file(
        cache_dir / "service-a", remote_dependency_config("service-a", "service-b")
    )
    create_config_file(
        cache_dir / "service-b", remote_dependency_config("service-b", "service-a")
    )

    run = run_devservices(tmp_path, "up", "--offline")

    assert run.returncode == 1
    assert (
        "Dependency cycle detected: service-b -> service-a -> service-b" in run.stdout
    )
    assert "Traceback" not in run.stderr


@pytest.mark.parametrize(
    "argv",
    [
        ["status", "--json"],
        ["list-services", "--json"],
        ["ls", "--json", "--all"],
        ["list-dependencies", "--json"],
    ],
)
def test_json_output_is_one_document_on_stdout(tmp_path: Path, argv: list[str]) -> None:
    create_config_file(
        tmp_path / "work",
        {
            "x-sentry-service-config": {
                "version": 0.1,
                "service_name": "example-service",
                "dependencies": {"redis": {"description": "Redis"}},
                "modes": {"default": ["redis"]},
            },
            "services": {"redis": {"image": "redis:6.2.14-alpine"}},
        },
    )

    run = run_devservices(tmp_path, *argv)

    assert run.returncode == 0
    assert isinstance(json.loads(run.stdout), dict)


@pytest.mark.parametrize("json_flag", [[], ["--json"]])
def test_list_dependencies_reports_dependency_cycle(
    tmp_path: Path, json_flag: list[str]
) -> None:
    cache_dir = (
        tmp_path
        / ".cache"
        / "sentry-devservices"
        / "dependencies"
        / DEPENDENCY_CONFIG_VERSION
    )
    create_config_file(
        tmp_path / "work", remote_dependency_config("service-a", "service-b")
    )
    create_config_file(
        cache_dir / "service-b", remote_dependency_config("service-b", "service-a")
    )
    create_config_file(
        cache_dir / "service-a", remote_dependency_config("service-a", "service-b")
    )

    run = run_devservices(tmp_path, "list-dependencies", *json_flag)

    assert run.returncode == 1
    error_output = run.stderr if json_flag else run.stdout
    assert (
        "Dependency cycle detected: service-a -> service-b -> service-a" in error_output
    )
    assert "Traceback" not in run.stderr
    if json_flag:
        assert run.stdout == ""


def test_tests_do_not_send_events_to_sentry() -> None:
    import sentry_sdk

    import devservices.main  # noqa: F401

    assert not sentry_sdk.get_client().is_active()


def _event_for(exc: BaseException) -> tuple[Event, Hint]:
    event: Event = {"level": "info", "contexts": {"trace": {"trace_id": "trace"}}}
    return event, {"exc_info": (type(exc), exc, None)}


def _compose_error(stderr: str) -> DockerComposeError:
    return DockerComposeError(
        command="docker compose up", returncode=1, stdout="", stderr=stderr
    )


@pytest.mark.parametrize(
    "exc",
    [
        DockerDaemonNotRunningError(),
        ConfigNotFoundError("No devservices configuration found in /work"),
        _compose_error(
            'Error response from daemon: Get "https://ghcr.io/v2/": dial tcp: lookup ghcr.io on 127.0.0.53:53: no such host'
        ),
        _compose_error(
            "Error response from daemon: error from registry: authentication failed"
        ),
        _compose_error("error getting credentials - err: exit status 1, out: ``"),
        _compose_error(
            "Error response from daemon: error from registry: Permission 'artifactregistry.repositories.downloadArtifacts' denied on resource"
        ),
        _compose_error(
            "Error response from daemon: driver failed programming external connectivity on endpoint taskbroker-taskbroker-1: Bind for 0.0.0.0:50051 failed: port is already allocated"
        ),
        _compose_error(
            "Error response from daemon: ports are not available: exposing port TCP 127.0.0.1:6379 -> 127.0.0.1:0: listen tcp4 127.0.0.1:6379: bind: address already in use"
        ),
    ],
)
def test_before_send_drops_environment_errors(exc: BaseException) -> None:
    from devservices.main import before_send_error

    assert before_send_error(*_event_for(exc)) is None


@pytest.mark.parametrize(
    "exc",
    [
        _compose_error(
            "Error response from daemon: removal of container 1f0507ba0a51 is already in progress"
        ),
        _compose_error(""),
        ValueError("boom"),
    ],
)
def test_before_send_keeps_other_errors(exc: BaseException) -> None:
    from devservices.main import before_send_error

    event, hint = _event_for(exc)

    assert before_send_error(event, hint) is event


def test_sentry_sdk_3_keeps_sentry_sdk_2_behavior() -> None:
    import logging

    from devservices.main import sentry_sdk_version_options

    logging_options, init_options = sentry_sdk_version_options(3)

    assert logging_options == {"level": logging.DEBUG, "event_level": logging.ERROR}
    assert init_options["attach_stacktrace"] is False
    data_collection = init_options["data_collection"]
    assert isinstance(data_collection, dict)
    assert data_collection["user_info"] is False
    assert data_collection["stack_frame_variables"] == {"mode": "denylist"}


def test_sentry_sdk_2_options() -> None:
    import logging

    from devservices.main import sentry_sdk_version_options

    assert sentry_sdk_version_options(2) == (
        {"sentry_logs_level": logging.DEBUG, "capture_sentry_logs": True},
        {},
    )


INTERRUPTIBLE_MAIN = """
import sys
import threading

import devservices.commands.list_services

def blocked(args):
    print("ready", flush=True)
    threading.Event().wait()

devservices.commands.list_services.list_services = blocked
sys.argv = ["devservices", "list-services"]

from devservices.main import main

main()
"""


def test_keyboard_interrupt_dies_by_sigint(tmp_path: Path) -> None:
    child = subprocess.Popen(
        [sys.executable, "-c", INTERRUPTIBLE_MAIN],
        cwd=tmp_path,
        env={**os.environ, "DEVSERVICES_DISABLE_SENTRY": "1", "HOME": str(tmp_path)},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert child.stdout is not None
    assert child.stdout.readline() == "ready\n"

    child.send_signal(signal.SIGINT)
    _, stderr = child.communicate(timeout=30)

    assert child.returncode == -signal.SIGINT
    assert stderr == "Interrupted\n"
