from __future__ import annotations

import json
import os
import shutil
from argparse import Namespace
from pathlib import Path
from unittest import mock

import pytest

from devservices import constants
from devservices.commands.list_dependencies import list_dependencies
from devservices.configs.service_config import Dependency
from devservices.configs.service_config import RemoteConfig
from devservices.configs.service_config import ServiceConfig
from devservices.constants import DEPENDENCY_CONFIG_VERSION
from devservices.constants import DependencyType
from devservices.exceptions import ConfigValidationError
from devservices.exceptions import DependencyCycleError
from devservices.exceptions import ServiceNotFoundError
from devservices.utils.services import Service
from testing.utils import create_config_file
from testing.utils import make_zip_bytes
from testing.utils import url_dispatch


def test_list_dependencies_no_config_file(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    os.chdir(tmp_path)

    args = Namespace(service_name=None, debug=False)

    with pytest.raises(SystemExit):
        list_dependencies(args)

    # Capture the printed output
    captured = capsys.readouterr()

    assert (
        f"No devservices configuration found in {tmp_path}/devservices/config.yml. Please specify a service (i.e. `devservices list-dependencies sentry`) or run the command from a directory with a devservices configuration."
        in captured.out.strip()
    )


@mock.patch("devservices.commands.list_dependencies.find_matching_service")
def test_list_dependencies_service_not_found(
    mock_find_matching_service: mock.Mock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = Namespace(service_name="nonexistent-service")
    mock_find_matching_service.side_effect = ServiceNotFoundError(
        "Service nonexistent-service not found"
    )

    with pytest.raises(SystemExit) as exc_info:
        list_dependencies(args)

    assert exc_info.value.code == 1

    mock_find_matching_service.assert_called_once_with(
        "nonexistent-service", config_path=None
    )
    captured = capsys.readouterr()
    assert "Service nonexistent-service not found" in captured.out


@mock.patch("devservices.commands.list_dependencies.find_matching_service")
def test_list_dependencies_config_error(
    mock_find_matching_service: mock.Mock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = Namespace(service_name="test-service")
    mock_find_matching_service.side_effect = ConfigValidationError(
        "Version is required in service config"
    )

    with pytest.raises(SystemExit) as exc_info:
        list_dependencies(args)

    assert exc_info.value.code == 1

    mock_find_matching_service.assert_called_once_with("test-service", config_path=None)
    captured = capsys.readouterr()
    assert "Version is required in service config" in captured.out


@mock.patch("devservices.commands.list_dependencies.find_matching_service")
def test_list_dependencies_no_dependencies(
    mock_find_matching_service: mock.Mock,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    args = Namespace(service_name="test-service")
    service = Service(
        name="test-service",
        repo_path=str(tmp_path),
        config=ServiceConfig(
            version=0.1,
            service_name="test-service",
            dependencies={},
            modes={"default": []},
        ),
    )
    mock_find_matching_service.return_value = service

    list_dependencies(args)

    mock_find_matching_service.assert_called_once_with("test-service", config_path=None)
    captured = capsys.readouterr()
    assert "No dependencies found for test-service" in captured.out


@mock.patch("devservices.commands.list_dependencies.find_matching_service")
def test_list_dependencies_with_dependencies(
    mock_find_matching_service: mock.Mock,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    args = Namespace(service_name="test-service")
    service = Service(
        name="test-service",
        repo_path=str(tmp_path),
        config=ServiceConfig(
            version=0.1,
            service_name="test-service",
            dependencies={
                "redis": Dependency(
                    description="Redis", dependency_type=DependencyType.COMPOSE
                ),
                "postgres": Dependency(
                    description="Postgres", dependency_type=DependencyType.COMPOSE
                ),
            },
            modes={"default": ["redis", "postgres"]},
        ),
    )
    mock_find_matching_service.return_value = service

    list_dependencies(args)

    mock_find_matching_service.assert_called_once_with("test-service", config_path=None)
    captured = capsys.readouterr()
    assert "Dependencies of test-service:" in captured.out
    assert "- redis: Redis" in captured.out
    assert "- postgres: Postgres" in captured.out


@mock.patch("devservices.commands.list_dependencies.find_matching_service")
def test_list_dependencies_json(
    mock_find_matching_service: mock.Mock,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    mock_find_matching_service.return_value = Service(
        name="test-service",
        repo_path=str(tmp_path),
        config=ServiceConfig(
            version=0.1,
            service_name="test-service",
            dependencies={
                "redis": Dependency(
                    description="Redis", dependency_type=DependencyType.COMPOSE
                ),
                "worker": Dependency(
                    description="Worker", dependency_type=DependencyType.SUPERVISOR
                ),
            },
            modes={"default": ["redis", "worker"]},
        ),
    )

    list_dependencies(Namespace(service_name="test-service", json=True))

    captured = capsys.readouterr()
    assert json.loads(captured.out) == {
        "service": "test-service",
        "dependencies": [
            {
                "name": "redis",
                "type": "compose",
                "description": "Redis",
                "dependencies": [],
            },
            {
                "name": "worker",
                "type": "supervisor",
                "description": "Worker",
                "dependencies": [],
            },
        ],
    }
    assert captured.err == ""


def test_list_dependencies_json_no_config_file(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    os.chdir(tmp_path)

    with pytest.raises(SystemExit) as exc_info:
        list_dependencies(Namespace(service_name=None, json=True))

    assert exc_info.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "No devservices configuration found" in captured.err


def _remote_dependency(name: str) -> dict[str, object]:
    return {
        "description": name.capitalize(),
        "remote": {
            "repo_name": name,
            "repo_link": f"https://github.com/getsentry/{name}",
            "branch": "main",
        },
    }


def _cache_remote_config(repo_name: str, config: dict[str, object]) -> None:
    create_config_file(
        Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR)
        / DEPENDENCY_CONFIG_VERSION
        / repo_name,
        config,
    )


def _parent_service(tmp_path: Path) -> Service:
    """parent -> redis, child; child (mode full) -> child-db, grandchild; grandchild -> grandchild-db."""
    _cache_remote_config(
        "child",
        {
            "x-sentry-service-config": {
                "version": 0.1,
                "service_name": "child",
                "dependencies": {
                    "child-db": {"description": "Child DB"},
                    "child-cache": {"description": "Child cache"},
                    "grandchild": _remote_dependency("grandchild"),
                },
                "modes": {
                    "default": ["child-db"],
                    "full": ["child-db", "grandchild"],
                },
            },
            "services": {
                "child-db": {"image": "postgres"},
                "child-cache": {"image": "redis"},
            },
        },
    )
    _cache_remote_config(
        "grandchild",
        {
            "x-sentry-service-config": {
                "version": 0.1,
                "service_name": "grandchild",
                "dependencies": {"grandchild-db": {"description": "Grandchild DB"}},
                "modes": {"default": ["grandchild-db"]},
            },
            "services": {"grandchild-db": {"image": "postgres"}},
        },
    )
    return Service(
        name="parent",
        repo_path=str(tmp_path),
        config=ServiceConfig(
            version=0.1,
            service_name="parent",
            dependencies={
                "redis": Dependency(
                    description="Redis", dependency_type=DependencyType.COMPOSE
                ),
                "child": Dependency(
                    description="Child",
                    dependency_type=DependencyType.SERVICE,
                    remote=RemoteConfig(
                        repo_name="child",
                        repo_link="https://github.com/getsentry/child",
                        branch="main",
                        mode="full",
                    ),
                ),
            },
            modes={"default": ["redis", "child"]},
        ),
    )


@mock.patch("devservices.commands.list_dependencies.find_matching_service")
def test_list_dependencies_nested(
    mock_find_matching_service: mock.Mock,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    mock_find_matching_service.return_value = _parent_service(tmp_path)

    list_dependencies(Namespace(service_name="parent"))

    assert capsys.readouterr().out == (
        "Dependencies of parent:\n"
        "- redis: Redis\n"
        "- child: Child\n"
        "  - child-db: Child DB\n"
        "  - grandchild: Grandchild\n"
        "    - grandchild-db: Grandchild DB\n"
    )


@mock.patch("devservices.commands.list_dependencies.find_matching_service")
def test_list_dependencies_json_nested(
    mock_find_matching_service: mock.Mock,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    mock_find_matching_service.return_value = _parent_service(tmp_path)

    list_dependencies(Namespace(service_name="parent", json=True))

    captured = capsys.readouterr()
    assert json.loads(captured.out) == {
        "service": "parent",
        "dependencies": [
            {
                "name": "redis",
                "type": "compose",
                "description": "Redis",
                "dependencies": [],
            },
            {
                "name": "child",
                "type": "service",
                "description": "Child",
                "dependencies": [
                    {
                        "name": "child-db",
                        "type": "compose",
                        "description": "Child DB",
                        "dependencies": [],
                    },
                    {
                        "name": "grandchild",
                        "type": "service",
                        "description": "Grandchild",
                        "dependencies": [
                            {
                                "name": "grandchild-db",
                                "type": "compose",
                                "description": "Grandchild DB",
                                "dependencies": [],
                            }
                        ],
                    },
                ],
            },
        ],
    }
    assert captured.err == ""


@mock.patch("devservices.commands.list_dependencies.find_matching_service")
def test_list_dependencies_cycle(
    mock_find_matching_service: mock.Mock,
    tmp_path: Path,
) -> None:
    _cache_remote_config(
        "child",
        {
            "x-sentry-service-config": {
                "version": 0.1,
                "service_name": "child",
                "dependencies": {"parent": _remote_dependency("parent")},
                "modes": {"default": ["parent"]},
            },
        },
    )
    _cache_remote_config(
        "parent",
        {
            "x-sentry-service-config": {
                "version": 0.1,
                "service_name": "parent",
                "dependencies": {"child": _remote_dependency("child")},
                "modes": {"default": ["child"]},
            },
        },
    )
    mock_find_matching_service.return_value = Service(
        name="parent",
        repo_path=str(tmp_path),
        config=ServiceConfig(
            version=0.1,
            service_name="parent",
            dependencies={
                "child": Dependency(
                    description="Child",
                    dependency_type=DependencyType.SERVICE,
                    remote=RemoteConfig(
                        repo_name="child",
                        repo_link="https://github.com/getsentry/child",
                        branch="main",
                    ),
                ),
            },
            modes={"default": ["child"]},
        ),
    )

    with pytest.raises(DependencyCycleError) as exc_info:
        list_dependencies(Namespace(service_name="parent"))

    assert exc_info.value.cycle == ["parent", "child", "parent"]


@mock.patch("devservices.commands.list_dependencies.find_matching_service")
def test_list_dependencies_fetches_uncached_remote_configs(
    mock_find_matching_service: mock.Mock,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    mock_find_matching_service.return_value = Service(
        name="parent",
        repo_path=str(tmp_path),
        config=ServiceConfig(
            version=0.1,
            service_name="parent",
            dependencies={
                "child": Dependency(
                    description="Child",
                    dependency_type=DependencyType.SERVICE,
                    remote=RemoteConfig(
                        repo_name="child",
                        repo_link="https://github.com/getsentry/child",
                        branch="main",
                    ),
                ),
            },
            modes={"default": ["child"]},
        ),
    )
    child_config = {
        "x-sentry-service-config": {
            "version": 0.1,
            "service_name": "child",
            "dependencies": {"child-db": {"description": "Child DB"}},
            "modes": {"default": ["child-db"]},
        },
        "services": {"child-db": {"image": "postgres"}},
    }

    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        side_effect=url_dispatch({"child": make_zip_bytes(child_config)}),
    ):
        list_dependencies(Namespace(service_name="parent"))

    assert capsys.readouterr().out == (
        "Dependencies of parent:\n- child: Child\n  - child-db: Child DB\n"
    )


def _no_network(request: object, timeout: float) -> object:
    raise AssertionError("--offline must not download remote configs")


@mock.patch("devservices.commands.list_dependencies.find_matching_service")
def test_list_dependencies_offline_marks_uncached_remote_configs(
    mock_find_matching_service: mock.Mock,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    mock_find_matching_service.return_value = _parent_service(tmp_path)
    grandchild_dir = (
        Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR)
        / DEPENDENCY_CONFIG_VERSION
        / "grandchild"
    )
    shutil.rmtree(grandchild_dir)

    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        side_effect=_no_network,
    ):
        list_dependencies(Namespace(service_name="parent", offline=True))

    assert capsys.readouterr().out == (
        "Dependencies of parent:\n"
        "- redis: Redis\n"
        "- child: Child\n"
        "  - child-db: Child DB\n"
        "  - grandchild: Grandchild (dependencies unknown: config not cached)\n"
    )


@mock.patch("devservices.commands.list_dependencies.find_matching_service")
def test_list_dependencies_json_offline_uncached_top_level(
    mock_find_matching_service: mock.Mock,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    mock_find_matching_service.return_value = _parent_service(tmp_path)
    shutil.rmtree(Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR))

    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        side_effect=_no_network,
    ):
        list_dependencies(Namespace(service_name="parent", json=True, offline=True))

    captured = capsys.readouterr()
    assert json.loads(captured.out) == {
        "service": "parent",
        "dependencies": [
            {
                "name": "redis",
                "type": "compose",
                "description": "Redis",
                "dependencies": [],
            },
            {
                "name": "child",
                "type": "service",
                "description": "Child",
                "dependencies": None,
            },
        ],
    }
    assert captured.err == ""
