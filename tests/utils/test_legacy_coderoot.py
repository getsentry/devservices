from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

import pytest

from devservices.utils.state import SCHEMA_VERSION
from devservices.utils.state import ServiceRepo
from devservices.utils.state import ServiceRuntime
from devservices.utils.state import State
from devservices.utils.state import StateTables
from testing.utils import create_mock_git_repo
from testing.utils import write_devenv_config
from testing.utils import write_pre_repo_state_db


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    return home


@pytest.fixture
def state_db(tmp_path: Path) -> Iterator[Path]:
    state_db_file = tmp_path / "state"
    with mock.patch("devservices.utils.state.STATE_DB_FILE", str(state_db_file)):
        yield state_db_file


def _repo(repo_path: Path) -> ServiceRepo:
    return ServiceRepo(str(repo_path), str(repo_path / "devservices" / "config.yml"))


def test_backfill_from_devenv_coderoot(
    tmp_path: Path, home: Path, state_db: Path
) -> None:
    coderoot = tmp_path / "src"
    basic = create_mock_git_repo("basic_repo", coderoot / "basic")
    child = create_mock_git_repo("child-service-repo", coderoot / "child")
    create_mock_git_repo("invalid_repo", coderoot / "invalid")
    write_devenv_config(home, str(coderoot))
    write_pre_repo_state_db(
        state_db,
        started={"basic": "default"},
        runtimes={"child-service": ServiceRuntime.LOCAL.value},
    )
    state = State()
    assert state.get_service_repos() == {
        "basic": _repo(basic),
        "child-service": _repo(child),
    }
    assert state.get_service_entries(StateTables.STARTED_SERVICES) == ["basic"]
    assert state.get_services_by_runtime(ServiceRuntime.LOCAL) == ["child-service"]


@pytest.mark.parametrize("coderoot", [None, ""], ids=["key-missing", "key-empty"])
def test_backfill_defaults_to_code_without_coderoot(
    home: Path, state_db: Path, coderoot: str | None
) -> None:
    basic = create_mock_git_repo("basic_repo", home / "code" / "basic")
    write_devenv_config(home, coderoot)
    write_pre_repo_state_db(state_db, started={"basic": "default"})
    assert State().get_service_repos() == {"basic": _repo(basic)}


def test_backfill_defaults_to_code_without_devenv_config(
    home: Path, state_db: Path
) -> None:
    basic = create_mock_git_repo("basic_repo", home / "code" / "basic")
    write_pre_repo_state_db(state_db, started={"basic": "default"})
    assert State().get_service_repos() == {"basic": _repo(basic)}


def test_backfill_keeps_unresolved_rows(home: Path, state_db: Path) -> None:
    write_pre_repo_state_db(
        state_db,
        started={"basic": "default"},
        runtimes={"child-service": ServiceRuntime.LOCAL.value},
    )
    state = State()
    assert state.get_service_repos() == {}
    assert state.get_service_entries(StateTables.STARTED_SERVICES) == ["basic"]
    assert state.get_services_by_runtime(ServiceRuntime.LOCAL) == ["child-service"]


def test_backfill_runs_once(home: Path, state_db: Path) -> None:
    write_pre_repo_state_db(state_db, started={"basic": "default"})
    State()
    conn = sqlite3.connect(state_db)
    assert conn.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
    conn.close()
    create_mock_git_repo("basic_repo", home / "code" / "basic")
    State._instance = None
    assert State().get_service_repos() == {}


def test_backfill_keeps_existing_record(
    tmp_path: Path, home: Path, state_db: Path
) -> None:
    create_mock_git_repo("basic_repo", home / "code" / "basic")
    recorded = create_mock_git_repo("basic_repo", tmp_path / "recorded")
    write_pre_repo_state_db(state_db, started={"basic": "default"})
    conn = sqlite3.connect(state_db)
    conn.execute(
        "CREATE TABLE service_repos (service_name TEXT PRIMARY KEY COLLATE NOCASE, "
        "repo_path TEXT NOT NULL, config_path TEXT NOT NULL)"
    )
    conn.execute(
        "INSERT INTO service_repos VALUES (?, ?, ?)",
        ("basic", str(recorded), _repo(recorded).config_path),
    )
    conn.commit()
    conn.close()
    assert State().get_service_repos() == {"basic": _repo(recorded)}


def test_new_database_is_current(home: Path, state_db: Path) -> None:
    State()
    assert os.path.exists(state_db)
    conn = sqlite3.connect(state_db)
    assert conn.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
    conn.close()
