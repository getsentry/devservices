from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

FAKE_TOOL = """#!/bin/sh
echo "${0##*/} $*" >> "$TOOL_LOG"
if [ "$1 $2" = "compose version" ]; then
    echo 2.30.0
fi
"""


def run_devservices(tmp_path: Path, *argv: str) -> tuple[int, list[str]]:
    """Run the CLI with fake docker, colima, limactl and devenv on PATH and return the tool calls."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("docker", "colima", "limactl", "devenv"):
        path = bin_dir / tool
        path.write_text(FAKE_TOOL)
        path.chmod(0o755)
    tool_log = tmp_path / "tools.log"
    workdir = tmp_path / "work"
    workdir.mkdir()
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
    return result.returncode, calls


@pytest.mark.parametrize("argv", [["--version"], ["--help"], []])
def test_no_docker_for_version_or_help(tmp_path: Path, argv: list[str]) -> None:
    returncode, calls = run_devservices(tmp_path, *argv)
    assert returncode == 0
    assert calls == []


def test_up_checks_docker(tmp_path: Path) -> None:
    _, calls = run_devservices(tmp_path, "up")
    assert calls[:2] == ["docker info", "docker compose version --short"]
