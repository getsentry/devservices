from __future__ import annotations

import fcntl
import io
import os
import shutil
import sqlite3
import subprocess
import zipfile
from collections.abc import Callable
from collections.abc import Mapping
from pathlib import Path
from unittest import mock

import yaml

from devservices import constants
from devservices.configs.service_config import default_config_path
from devservices.constants import DEVSERVICES_DIR_NAME
from devservices.utils.state import State

TESTING_DIR = os.path.abspath(os.path.dirname(__file__))


def get_resource_path(resource_name: str) -> Path:
    return Path(TESTING_DIR, "resources", resource_name)


def create_config_file(tmp_path: Path, config: Mapping[str, object]) -> None:
    devservices_dir = Path(tmp_path, DEVSERVICES_DIR_NAME)
    devservices_dir.mkdir(parents=True, exist_ok=True)
    tmp_file = Path(devservices_dir, "config.yml")
    with tmp_file.open("w") as f:
        yaml.dump(config, f, sort_keys=False, default_flow_style=False)


def run_git_command(command: list[str], cwd: Path) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=devservices tests",
            "-c",
            "user.email=devservices-tests@example.com",
            *command,
        ],
        cwd=cwd,
        check=True,
        stdout=subprocess.DEVNULL,
    )


def create_mock_git_repo(test_repo_src: str, path: Path) -> Path:
    resource_path = get_resource_path(test_repo_src)
    shutil.copytree(resource_path, path)
    run_git_command(["-c", "init.defaultBranch=main", "init"], cwd=path)
    run_git_command(["add", "."], cwd=path)
    run_git_command(["commit", "-m", "Initial commit"], cwd=path)
    return path


def make_zip_bytes(
    config: Mapping[str, object] | str | None = None,
    prefix: str = "owner-repo-abc123",
) -> bytes:
    """Build an in-memory GitHub-style zipball with a devservices/config.yml entry."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        if config is not None:
            content = config if isinstance(config, str) else yaml.dump(config)
            zf.writestr(f"{prefix}/devservices/config.yml", content)
    return buf.getvalue()


def make_urlopen_response(zip_bytes: bytes) -> mock.MagicMock:
    resp = mock.MagicMock()
    resp.read.return_value = zip_bytes
    resp.__enter__ = mock.Mock(return_value=resp)
    resp.__exit__ = mock.Mock(return_value=False)
    return resp


def url_dispatch(
    zip_bytes_by_repo_name: dict[str, bytes],
) -> Callable[..., mock.MagicMock]:
    """Return a urlopen side_effect that routes requests by repo name in the URL."""

    def _side_effect(request: mock.MagicMock, timeout: float) -> mock.MagicMock:
        url = request.full_url
        for repo_name, zip_bytes in zip_bytes_by_repo_name.items():
            if f"/{repo_name}/" in url:
                return make_urlopen_response(zip_bytes)
        raise AssertionError(f"No mock zip configured for URL: {url}")

    return _side_effect


def record_service_repo(service_name: str, repo_path: str | Path) -> None:
    """Record repo_path in state as the repository that a service was started from."""
    State().update_service_repo(
        service_name, str(repo_path), default_config_path(str(repo_path))
    )


def write_pre_repo_state_db(
    state_db_file: str | Path,
    started: Mapping[str, str] | None = None,
    runtimes: Mapping[str, str] | None = None,
) -> None:
    """Write a state database as devservices 1.x wrote it, before state recorded repositories.

    started maps a service name to its mode, and runtimes maps it to its runtime.
    The schema is copied from devservices/utils/state.py before schema version 1.
    """
    Path(state_db_file).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(state_db_file)
    for table in ("started_services", "starting_services"):
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {table} (
                service_name TEXT PRIMARY KEY,
                mode TEXT,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """
        )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS service_runtime (
            service_name TEXT PRIMARY KEY,
            runtime TEXT
            timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """
    )
    conn.executemany(
        "INSERT INTO started_services (service_name, mode) VALUES (?, ?)",
        (started or {}).items(),
    )
    conn.executemany(
        "INSERT INTO service_runtime (service_name, runtime) VALUES (?, ?)",
        (runtimes or {}).items(),
    )
    conn.commit()
    conn.close()


def write_devenv_config(home: Path, coderoot: str | None) -> None:
    """Write devenv's config under home, with coderoot when it is not None."""
    config_dir = home / ".config" / "sentry-devenv"
    config_dir.mkdir(parents=True, exist_ok=True)
    lines = ["[devenv]"] + ([f"coderoot = {coderoot}"] if coderoot is not None else [])
    (config_dir / "config.ini").write_text("\n".join(lines) + "\n")


def compose_project_lock_is_held(project_name: str) -> bool:
    """Whether another open file holds the lock that devservices takes to change a compose project's containers."""
    path = os.path.join(
        constants.DEVSERVICES_LOCAL_DIR, "compose-locks", f"{project_name}.lock"
    )
    with open(path, "a+") as f:
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        return False
