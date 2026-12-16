from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

import pytest

from devservices.constants import DEPENDENCY_CONFIG_VERSION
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
