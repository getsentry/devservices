from __future__ import annotations

import os
from argparse import Namespace
from pathlib import Path
from unittest import mock

import pytest

from devservices.commands.list_services import list_services
from devservices.utils.state import State
from devservices.utils.state import StateTables
from testing.utils import create_config_file
from testing.utils import create_mock_git_repo
from testing.utils import record_service_repo


@mock.patch("devservices.utils.state.State.get_service_entries")
@mock.patch("devservices.utils.state.State.get_active_modes_for_service")
def test_list_running_services_starting(
    mock_get_active_modes_for_service: mock.Mock,
    mock_get_service_entries: mock.Mock,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with (
        mock.patch("devservices.utils.state.STATE_DB_FILE", str(tmp_path / "state")),
    ):
        mock_get_service_entries.side_effect = [["example-service"], []]
        mock_get_active_modes_for_service.side_effect = [["default"], []]
        config = {
            "x-sentry-service-config": {
                "version": 0.1,
                "service_name": "example-service",
                "dependencies": {
                    "redis": {"description": "Redis"},
                    "clickhouse": {"description": "Clickhouse"},
                },
                "modes": {"default": ["redis", "clickhouse"]},
            },
            "services": {
                "redis": {"image": "redis:6.2.14-alpine"},
                "clickhouse": {
                    "image": "altinity/clickhouse-server:23.8.11.29.altinitystable"
                },
            },
        }
        create_config_file(tmp_path / "code" / "example-service", config)
        record_service_repo(
            "example-service", str(tmp_path / "code" / "example-service")
        )

        args = Namespace(service_name=None, all=False)
        list_services(args)

        mock_get_service_entries.assert_has_calls(
            [
                mock.call(StateTables.STARTING_SERVICES),
                mock.call(StateTables.STARTED_SERVICES),
            ]
        )

        # Capture the printed output
        captured = capsys.readouterr()

        assert (
            captured.out
            == f"Running services:\n- example-service\n  modes: ['default']\n  status: starting\n  location: {tmp_path / 'code' / 'example-service'}\n"
        )


@mock.patch("devservices.utils.state.State.get_service_entries")
@mock.patch("devservices.utils.state.State.get_active_modes_for_service")
def test_list_running_services_started(
    mock_get_active_modes_for_service: mock.Mock,
    mock_get_service_entries: mock.Mock,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with (
        mock.patch("devservices.utils.state.STATE_DB_FILE", str(tmp_path / "state")),
    ):
        mock_get_service_entries.side_effect = [[], ["example-service"]]
        mock_get_active_modes_for_service.side_effect = [[], ["default"]]
        config = {
            "x-sentry-service-config": {
                "version": 0.1,
                "service_name": "example-service",
                "dependencies": {
                    "redis": {"description": "Redis"},
                    "clickhouse": {"description": "Clickhouse"},
                },
                "modes": {"default": ["redis", "clickhouse"]},
            },
            "services": {
                "redis": {"image": "redis:6.2.14-alpine"},
                "clickhouse": {
                    "image": "altinity/clickhouse-server:23.8.11.29.altinitystable"
                },
            },
        }
        create_config_file(tmp_path / "code" / "example-service", config)
        record_service_repo(
            "example-service", str(tmp_path / "code" / "example-service")
        )

        args = Namespace(service_name=None, all=False)
        list_services(args)

        mock_get_service_entries.assert_has_calls(
            [
                mock.call(StateTables.STARTING_SERVICES),
                mock.call(StateTables.STARTED_SERVICES),
            ]
        )

        # Capture the printed output
        captured = capsys.readouterr()

        assert (
            captured.out
            == f"Running services:\n- example-service\n  modes: ['default']\n  status: started\n  location: {tmp_path / 'code' / 'example-service'}\n"
        )


@mock.patch("devservices.utils.state.State.get_service_entries")
@mock.patch("devservices.utils.state.State.get_active_modes_for_service")
def test_list_running_services_config_error(
    mock_get_active_modes_for_service: mock.Mock,
    mock_get_service_entries: mock.Mock,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with (
        mock.patch("devservices.utils.state.STATE_DB_FILE", str(tmp_path / "state")),
    ):
        mock_get_service_entries.side_effect = [[], ["example-service"]]
        mock_get_active_modes_for_service.side_effect = [[], ["default"]]
        config = {
            "x-sentry-service-config": {
                "version": 0.1,
                "service_name": "example-service",
                "dependencies": {
                    "redis": {"description": "Redis"},
                    "clickhouse": {"description": "Clickhouse"},
                },
                "modes": {"default": ["redis", "clickhouse"]},
            },
            "services": {
                "redis": {"image": "redis:6.2.14-alpine"},
            },
        }
        create_config_file(tmp_path / "code" / "example-service", config)
        record_service_repo(
            "example-service", str(tmp_path / "code" / "example-service")
        )

        args = Namespace(service_name=None, all=False)
        list_services(args)

        captured = capsys.readouterr()

        assert (
            captured.out
            == f"\x1b[0;33m{tmp_path / 'code' / 'example-service'} was found with an invalid config\x1b[0m\n\x1b[0;31mDependency 'clickhouse' is not remote but is not defined in docker-compose services or x-programs\x1b[0m\n"
        )


@mock.patch("devservices.utils.state.State.get_service_entries")
@mock.patch("devservices.utils.state.State.get_active_modes_for_service")
def test_list_all_services(
    mock_get_active_modes_for_service: mock.Mock,
    mock_get_service_entries: mock.Mock,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with (
        mock.patch("devservices.utils.state.STATE_DB_FILE", str(tmp_path / "state")),
    ):
        mock_get_service_entries.side_effect = [[], ["example-service"]]
        mock_get_active_modes_for_service.side_effect = [[], ["default"]]
        config = {
            "x-sentry-service-config": {
                "version": 0.1,
                "service_name": "example-service",
                "dependencies": {
                    "redis": {"description": "Redis"},
                    "clickhouse": {"description": "Clickhouse"},
                },
                "modes": {"default": ["redis", "clickhouse"]},
            },
            "services": {
                "redis": {"image": "redis:6.2.14-alpine"},
                "clickhouse": {
                    "image": "altinity/clickhouse-server:23.8.11.29.altinitystable"
                },
            },
        }
        create_config_file(tmp_path / "code" / "example-service", config)
        record_service_repo(
            "example-service", str(tmp_path / "code" / "example-service")
        )

        args = Namespace(service_name=None, all=True)
        list_services(args)

        mock_get_service_entries.assert_has_calls(
            [
                mock.call(StateTables.STARTING_SERVICES),
                mock.call(StateTables.STARTED_SERVICES),
            ]
        )

        # Capture the printed output
        captured = capsys.readouterr()

        assert (
            captured.out
            == f"Known services:\n- example-service\n  modes: ['default']\n  status: started\n  location: {tmp_path / 'code' / 'example-service'}\n"
        )


def test_list_services_includes_current_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    create_mock_git_repo("basic_repo", tmp_path / "basic")
    os.chdir(tmp_path / "basic")
    with mock.patch("devservices.utils.state.STATE_DB_FILE", str(tmp_path / "state")):
        list_services(Namespace(all=True))
    assert capsys.readouterr().out == (
        f"Known services:\n- basic\n  modes: []\n  status: stopped\n"
        f"  location: {tmp_path / 'basic'}\n"
    )


def test_list_services_none_known(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    os.chdir(tmp_path)
    with mock.patch("devservices.utils.state.STATE_DB_FILE", str(tmp_path / "state")):
        list_services(Namespace(all=True))
    assert "No services found. devservices lists the services" in (
        capsys.readouterr().out
    )


def test_list_running_services_unresolved(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    os.chdir(tmp_path)
    with mock.patch("devservices.utils.state.STATE_DB_FILE", str(tmp_path / "state")):
        State().update_service_entry(
            "unresolved", "default", StateTables.STARTED_SERVICES
        )
        list_services(Namespace(all=False))
    out = capsys.readouterr().out
    assert "- unresolved\n  status: running\n  location: unknown\n" in out
    assert "Run `devservices up` in unresolved's repository" in out
