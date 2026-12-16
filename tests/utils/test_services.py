from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

import pytest

from devservices.exceptions import ConfigNotFoundError
from devservices.exceptions import ConfigParseError
from devservices.exceptions import ServiceNotFoundError
from devservices.utils.services import find_matching_service
from devservices.utils.services import get_active_service_names
from devservices.utils.services import get_known_services
from devservices.utils.state import ServiceRuntime
from devservices.utils.state import State
from devservices.utils.state import StateTables
from testing.utils import create_mock_git_repo


@pytest.fixture
def state_db(tmp_path: Path) -> Iterator[Path]:
    state_db_file = tmp_path / "state"
    with mock.patch("devservices.utils.state.STATE_DB_FILE", str(state_db_file)):
        yield state_db_file


@pytest.fixture
def elsewhere(tmp_path: Path) -> Path:
    """A current directory that is not a devservices repository."""
    path = tmp_path / "elsewhere"
    path.mkdir()
    os.chdir(path)
    return path


def test_find_matching_service_with_config_path(tmp_path: Path) -> None:
    """Test config_path loads from the specified file with repo_path as cwd."""
    devservices_dir = tmp_path / "devservices"
    devservices_dir.mkdir()
    config_file = devservices_dir / "config.yml"
    config_file.write_text(
        "x-sentry-service-config:\n"
        "    version: 0.1\n"
        "    service_name: my-service\n"
        "    dependencies: {}\n"
        "    modes:\n"
        "      default: []\n"
    )
    service = find_matching_service(config_path=str(config_file))
    assert service.name == "my-service"
    assert service.repo_path == os.getcwd()


def test_find_matching_service_with_config_path_not_found() -> None:
    """Test config_path with a nonexistent file."""
    with pytest.raises(ConfigNotFoundError):
        find_matching_service(config_path="/nonexistent/path/config.yml")


def test_find_matching_service_from_current_directory(
    tmp_path: Path, state_db: Path
) -> None:
    repo_path = create_mock_git_repo("basic_repo", tmp_path / "basic")
    os.chdir(repo_path)
    service = find_matching_service()
    assert service.name == "basic"
    assert service.repo_path == str(repo_path)


def test_find_matching_service_by_name_in_current_directory(
    tmp_path: Path, state_db: Path
) -> None:
    repo_path = create_mock_git_repo("basic_repo", tmp_path / "basic")
    os.chdir(repo_path)
    assert find_matching_service("BASIC").repo_path == str(repo_path)


def test_find_matching_service_by_name_from_state(
    tmp_path: Path, state_db: Path, elsewhere: Path
) -> None:
    repo_path = create_mock_git_repo("basic_repo", tmp_path / "basic")
    State().update_service_repo_path("basic", str(repo_path))
    service = find_matching_service("basic")
    assert service.name == "basic"
    assert service.repo_path == str(repo_path)


def test_find_matching_service_prefers_current_directory(
    tmp_path: Path, state_db: Path
) -> None:
    recorded = create_mock_git_repo("basic_repo", tmp_path / "recorded")
    current = create_mock_git_repo("basic_repo", tmp_path / "current")
    State().update_service_repo_path("basic", str(recorded))
    os.chdir(current)
    assert find_matching_service("basic").repo_path == str(current)


def test_find_matching_service_not_found(state_db: Path, elsewhere: Path) -> None:
    with pytest.raises(ServiceNotFoundError) as excinfo:
        find_matching_service("basic")
    assert str(excinfo.value).startswith("Service 'basic' not found.")
    assert "Run the command from basic's repository." in str(excinfo.value)


def test_find_matching_service_recorded_repository_removed(
    tmp_path: Path, state_db: Path, elsewhere: Path
) -> None:
    State().update_service_repo_path("basic", str(tmp_path / "removed"))
    with pytest.raises(ServiceNotFoundError):
        find_matching_service("basic")


def test_find_matching_service_recorded_repository_has_other_service(
    tmp_path: Path, state_db: Path, elsewhere: Path
) -> None:
    repo_path = create_mock_git_repo("basic_repo", tmp_path / "basic")
    State().update_service_repo_path("renamed", str(repo_path))
    with pytest.raises(ServiceNotFoundError):
        find_matching_service("renamed")


def test_find_matching_service_recorded_repository_invalid_config(
    tmp_path: Path,
    state_db: Path,
    elsewhere: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo_path = create_mock_git_repo("invalid_repo", tmp_path / "invalid")
    State().update_service_repo_path("invalid", str(repo_path))
    with pytest.raises(ConfigParseError):
        find_matching_service("invalid")
    assert f"{repo_path} was found with an invalid config" in capsys.readouterr().out


def test_get_known_services(tmp_path: Path, state_db: Path) -> None:
    recorded = create_mock_git_repo("child-service-repo", tmp_path / "child")
    current = create_mock_git_repo("basic_repo", tmp_path / "basic")
    state = State()
    state.update_service_repo_path("child-service", str(recorded))
    state.update_service_repo_path("removed", str(tmp_path / "removed"))
    os.chdir(current)
    services = get_known_services()
    assert [(service.name, service.repo_path) for service in services] == [
        ("basic", str(current)),
        ("child-service", str(recorded)),
    ]


def test_get_active_service_names_keeps_recorded_services(
    tmp_path: Path, state_db: Path, elsewhere: Path
) -> None:
    repo_path = create_mock_git_repo("basic_repo", tmp_path / "basic")
    state = State()
    state.update_service_repo_path("basic", str(repo_path))
    state.update_service_entry("basic", "default", StateTables.STARTED_SERVICES)
    assert get_active_service_names(clean_stale_entries=True) == {"basic"}
    assert state.get_service_entries(StateTables.STARTED_SERVICES) == ["basic"]


def test_get_active_service_names_removes_stale_services(
    tmp_path: Path,
    state_db: Path,
    elsewhere: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    state = State()
    state.update_service_repo_path("basic", str(tmp_path / "removed"))
    state.update_service_entry("basic", "default", StateTables.STARTING_SERVICES)
    state.update_service_runtime("basic", ServiceRuntime.LOCAL)
    assert get_active_service_names(clean_stale_entries=True) == set()
    assert state.get_service_entries(StateTables.STARTING_SERVICES) == []
    assert state.get_services_by_runtime(ServiceRuntime.LOCAL) == []
    assert state.get_service_repo_path("basic") is None
    assert "Removed basic from devservices state" in capsys.readouterr().out


def _write_state_without_repo_paths(state_db: Path) -> None:
    """Write the schema and a started row as devservices wrote them before it recorded repositories."""
    conn = sqlite3.connect(state_db)
    conn.execute(
        "CREATE TABLE started_services (service_name TEXT PRIMARY KEY, mode TEXT, "
        "timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
    )
    conn.execute(
        "INSERT INTO started_services (service_name, mode) VALUES ('basic', 'default')"
    )
    conn.commit()
    conn.close()


def test_get_active_service_names_old_row_resolves_from_current_directory(
    tmp_path: Path, state_db: Path
) -> None:
    _write_state_without_repo_paths(state_db)
    repo_path = create_mock_git_repo("basic_repo", tmp_path / "basic")
    os.chdir(repo_path)
    assert get_active_service_names(clean_stale_entries=True) == {"basic"}
    assert State().get_service_entries(StateTables.STARTED_SERVICES) == ["basic"]


def test_get_active_service_names_old_row_elsewhere_is_stale(
    state_db: Path, elsewhere: Path
) -> None:
    _write_state_without_repo_paths(state_db)
    assert get_active_service_names(clean_stale_entries=True) == set()
    assert State().get_service_entries(StateTables.STARTED_SERVICES) == []
