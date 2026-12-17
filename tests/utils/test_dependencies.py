from __future__ import annotations

import io
import os
import urllib.error
import zipfile
from email.message import Message
from pathlib import Path
from unittest import mock

import pytest
import yaml

from devservices import constants
from devservices.configs.service_config import Dependency
from devservices.configs.service_config import RemoteConfig
from devservices.configs.service_config import ServiceConfig
from devservices.constants import CONFIG_FILE_NAME
from devservices.constants import DEPENDENCY_CONFIG_VERSION
from devservices.constants import DEVSERVICES_DIR_NAME
from devservices.constants import DependencyType
from devservices.exceptions import DependencyCycleError
from devservices.exceptions import DependencyError
from devservices.exceptions import DependencyNotInstalledError
from devservices.exceptions import GitHubTokenRejectedError
from devservices.exceptions import InvalidDependencyConfigError
from devservices.exceptions import ModeDoesNotExistError
from devservices.utils.dependencies import DependencyGraph
from devservices.utils.dependencies import DependencyNode
from devservices.utils.dependencies import DependencyUpdateMode
from devservices.utils.dependencies import InstalledRemoteDependency
from devservices.utils.dependencies import _fetch_dependency
from devservices.utils.dependencies import construct_dependency_graph
from devservices.utils.dependencies import get_installed_remote_dependencies
from devservices.utils.dependencies import get_non_shared_remote_dependencies
from devservices.utils.dependencies import install_and_verify_dependencies
from devservices.utils.dependencies import install_dependencies
from devservices.utils.dependencies import install_dependency
from devservices.utils.dependencies import verify_local_dependencies
from devservices.utils.services import Service
from devservices.utils.services import find_matching_service
from devservices.utils.services import get_active_service_names
from devservices.utils.state import ServiceRuntime
from devservices.utils.state import State
from devservices.utils.state import StateTables
from testing.utils import create_config_file
from testing.utils import make_urlopen_response as _make_urlopen_response
from testing.utils import make_zip_bytes as _make_zip_bytes
from testing.utils import record_service_repo
from testing.utils import url_dispatch as _url_dispatch
from testing.utils import write_devenv_config
from testing.utils import write_pre_repo_state_db

BASIC_SERVICE_CONFIG = {
    "x-sentry-service-config": {
        "version": 0.1,
        "service_name": "basic",
        "dependencies": {},
        "modes": {"default": []},
    }
}

INVALID_SERVICE_CONFIG_YAML = "not_a_service_config: true\n"


def test_fetch_dependency_success(tmp_path: Path) -> None:
    dep = RemoteConfig(
        repo_name="test-repo",
        branch="main",
        repo_link="https://github.com/getsentry/test-repo",
    )
    zip_bytes = _make_zip_bytes(BASIC_SERVICE_CONFIG)
    dest = str(tmp_path / "dest")
    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        return_value=_make_urlopen_response(zip_bytes),
    ):
        _fetch_dependency(dep, dest)
    assert (Path(dest) / DEVSERVICES_DIR_NAME / CONFIG_FILE_NAME).exists()


def test_fetch_dependency_uses_authenticated_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    dep = RemoteConfig(
        repo_name="test-repo",
        branch="main",
        repo_link="https://github.com/getsentry/test-repo",
    )
    zip_bytes = _make_zip_bytes(BASIC_SERVICE_CONFIG)
    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        return_value=_make_urlopen_response(zip_bytes),
    ) as urlopen_mock:
        _fetch_dependency(dep, str(tmp_path / "dest"))
    req = urlopen_mock.call_args.args[0]
    # Sent as an unredirected header so it isn't forwarded to the redirect host.
    assert req.unredirected_hdrs.get("Authorization") == "Bearer tok"
    assert "Authorization" not in req.headers


def test_fetch_dependency_network_error(tmp_path: Path) -> None:
    dep = RemoteConfig(
        repo_name="test-repo",
        branch="main",
        repo_link="https://github.com/getsentry/test-repo",
    )
    with (
        mock.patch("devservices.utils.retry.time.sleep"),
        mock.patch(
            "devservices.utils.dependencies.urllib.request.urlopen",
            side_effect=urllib.error.URLError("connection refused"),
        ),
        pytest.raises(DependencyError),
    ):
        _fetch_dependency(dep, str(tmp_path / "dest"))


def test_fetch_dependency_client_error_not_retried(tmp_path: Path) -> None:
    dep = RemoteConfig(
        repo_name="test-repo",
        branch="main",
        repo_link="https://github.com/getsentry/test-repo",
    )
    http_error = urllib.error.HTTPError(
        url="https://api.github.com/repos/getsentry/test-repo/zipball/main",
        code=404,
        msg="Not Found",
        hdrs=Message(),
        fp=None,
    )
    urlopen_mock = mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        side_effect=http_error,
    )
    with urlopen_mock as mock_urlopen, pytest.raises(DependencyError):
        _fetch_dependency(dep, str(tmp_path / "dest"))
    # Client errors won't fix themselves, so urlopen is only ever called once.
    mock_urlopen.assert_called_once()


def _http_error(
    code: int, msg: str, headers: dict[str, str] | None = None
) -> urllib.error.HTTPError:
    hdrs = Message()
    for name, value in (headers or {}).items():
        hdrs[name] = value
    return urllib.error.HTTPError(
        url="https://api.github.com/repos/getsentry/test-repo/zipball/main",
        code=code,
        msg=msg,
        hdrs=hdrs,
        fp=None,
    )


@pytest.mark.parametrize(
    ("code", "msg"),
    [(500, "Internal Server Error"), (503, "Service Unavailable"), (429, "Too Many")],
)
def test_fetch_dependency_retries_transient_http_error(
    tmp_path: Path, code: int, msg: str
) -> None:
    dep = RemoteConfig(
        repo_name="test-repo",
        branch="main",
        repo_link="https://github.com/getsentry/test-repo",
    )
    zip_bytes = _make_zip_bytes(BASIC_SERVICE_CONFIG)
    dest = str(tmp_path / "dest")
    with (
        mock.patch("devservices.utils.retry.time.sleep") as mock_sleep,
        mock.patch(
            "devservices.utils.dependencies.urllib.request.urlopen",
            side_effect=[
                _http_error(code, msg),
                _http_error(code, msg),
                _make_urlopen_response(zip_bytes),
            ],
        ) as mock_urlopen,
    ):
        _fetch_dependency(dep, dest)
    assert mock_urlopen.call_count == 3
    assert [c.args[0] for c in mock_sleep.call_args_list] == [1.0, 2.0]
    assert (Path(dest) / DEVSERVICES_DIR_NAME / CONFIG_FILE_NAME).exists()


def test_fetch_dependency_server_error_exhausts_retries(tmp_path: Path) -> None:
    dep = RemoteConfig(
        repo_name="test-repo",
        branch="main",
        repo_link="https://github.com/getsentry/test-repo",
    )
    with (
        mock.patch("devservices.utils.retry.time.sleep") as mock_sleep,
        mock.patch(
            "devservices.utils.dependencies.urllib.request.urlopen",
            side_effect=_http_error(500, "Internal Server Error"),
        ) as mock_urlopen,
        pytest.raises(DependencyError) as exc_info,
    ):
        _fetch_dependency(dep, str(tmp_path / "dest"))
    assert mock_urlopen.call_count == 5
    assert [c.args[0] for c in mock_sleep.call_args_list] == [1.0, 2.0, 4.0, 8.0]
    # The underlying cause is surfaced so CI logs show what actually failed.
    assert str(exc_info.value) == (
        "DependencyError: test-repo (https://github.com/getsentry/test-repo) on main "
        "(HTTPError: HTTP Error 500: Internal Server Error)"
    )


@pytest.mark.parametrize(("code", "msg"), [(401, "Unauthorized"), (403, "Forbidden")])
def test_fetch_dependency_retries_rejected_token_without_it(
    code: int,
    msg: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "expired-token")
    monkeypatch.setattr("devservices.utils.github._invalid_token_warned", False)
    dep = RemoteConfig(
        repo_name="test-repo",
        branch="main",
        repo_link="https://github.com/getsentry/test-repo",
    )
    dest = str(tmp_path / "dest")
    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        side_effect=[
            _http_error(code, msg),
            _make_urlopen_response(_make_zip_bytes(BASIC_SERVICE_CONFIG)),
        ],
    ) as mock_urlopen:
        _fetch_dependency(dep, dest)

    first_request, retry_request = (c.args[0] for c in mock_urlopen.call_args_list)
    assert first_request.has_header("Authorization")
    assert not retry_request.has_header("Authorization")
    assert (Path(dest) / DEVSERVICES_DIR_NAME / CONFIG_FILE_NAME).exists()
    assert (
        f"GitHub rejected the token from GITHUB_TOKEN, GH_TOKEN, or `gh auth token` (HTTP {code})"
        in capsys.readouterr().out
    )


def test_fetch_dependency_token_rate_limit_not_retried_without_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "valid-token")
    dep = RemoteConfig(
        repo_name="test-repo",
        branch="main",
        repo_link="https://github.com/getsentry/test-repo",
    )
    with (
        mock.patch(
            "devservices.utils.dependencies.urllib.request.urlopen",
            side_effect=_http_error(
                403, "rate limit exceeded", {"X-RateLimit-Remaining": "0"}
            ),
        ) as mock_urlopen,
        pytest.raises(DependencyError) as exc_info,
    ):
        _fetch_dependency(dep, str(tmp_path / "dest"))

    mock_urlopen.assert_called_once()
    assert isinstance(exc_info.value.__cause__, urllib.error.HTTPError)


def test_fetch_dependency_reports_rejected_token_when_retry_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "expired-token")
    dep = RemoteConfig(
        repo_name="test-repo",
        branch="main",
        repo_link="https://github.com/getsentry/test-repo",
    )
    with (
        mock.patch(
            "devservices.utils.dependencies.urllib.request.urlopen",
            side_effect=[
                _http_error(401, "Unauthorized"),
                _http_error(404, "Not Found"),
            ],
        ) as mock_urlopen,
        pytest.raises(DependencyError) as exc_info,
    ):
        _fetch_dependency(dep, str(tmp_path / "dest"))

    assert mock_urlopen.call_count == 2
    assert isinstance(exc_info.value.__cause__, GitHubTokenRejectedError)
    assert exc_info.value.__cause__.token_status == 401
    assert exc_info.value.__cause__.status == 404


def test_fetch_dependency_retries_transient_error_after_rejected_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "expired-token")
    dep = RemoteConfig(
        repo_name="test-repo",
        branch="main",
        repo_link="https://github.com/getsentry/test-repo",
    )
    dest = str(tmp_path / "dest")
    with (
        mock.patch("devservices.utils.retry.time.sleep"),
        mock.patch(
            "devservices.utils.dependencies.urllib.request.urlopen",
            side_effect=[
                _http_error(401, "Unauthorized"),
                _http_error(503, "Service Unavailable"),
                _http_error(401, "Unauthorized"),
                _make_urlopen_response(_make_zip_bytes(BASIC_SERVICE_CONFIG)),
            ],
        ) as mock_urlopen,
    ):
        _fetch_dependency(dep, dest)

    assert mock_urlopen.call_count == 4
    assert (Path(dest) / DEVSERVICES_DIR_NAME / CONFIG_FILE_NAME).exists()


def test_fetch_dependency_unauthorized_without_token_not_retried(
    tmp_path: Path,
) -> None:
    dep = RemoteConfig(
        repo_name="test-repo",
        branch="main",
        repo_link="https://github.com/getsentry/test-repo",
    )
    with (
        mock.patch(
            "devservices.utils.dependencies.urllib.request.urlopen",
            side_effect=_http_error(401, "Unauthorized"),
        ) as mock_urlopen,
        pytest.raises(DependencyError) as exc_info,
    ):
        _fetch_dependency(dep, str(tmp_path / "dest"))

    mock_urlopen.assert_called_once()
    assert isinstance(exc_info.value.__cause__, urllib.error.HTTPError)


def test_fetch_dependency_read_error(tmp_path: Path) -> None:
    dep = RemoteConfig(
        repo_name="test-repo",
        branch="main",
        repo_link="https://github.com/getsentry/test-repo",
    )
    resp = mock.MagicMock()
    resp.read.side_effect = ConnectionResetError("connection reset")
    resp.__enter__ = mock.Mock(return_value=resp)
    resp.__exit__ = mock.Mock(return_value=False)
    with (
        mock.patch("devservices.utils.retry.time.sleep"),
        mock.patch(
            "devservices.utils.dependencies.urllib.request.urlopen",
            return_value=resp,
        ),
        pytest.raises(DependencyError),
    ):
        _fetch_dependency(dep, str(tmp_path / "dest"))


def test_fetch_dependency_bad_zip(tmp_path: Path) -> None:
    dep = RemoteConfig(
        repo_name="test-repo",
        branch="main",
        repo_link="https://github.com/getsentry/test-repo",
    )
    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        return_value=_make_urlopen_response(b"not a zip"),
    ):
        with pytest.raises(DependencyError):
            _fetch_dependency(dep, str(tmp_path / "dest"))


def test_fetch_dependency_empty_zip(tmp_path: Path) -> None:
    dep = RemoteConfig(
        repo_name="test-repo",
        branch="main",
        repo_link="https://github.com/getsentry/test-repo",
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w"):
        pass
    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        return_value=_make_urlopen_response(buf.getvalue()),
    ):
        with pytest.raises(DependencyError):
            _fetch_dependency(dep, str(tmp_path / "dest"))


def test_fetch_dependency_no_devservices_dir(tmp_path: Path) -> None:
    dep = RemoteConfig(
        repo_name="test-repo",
        branch="main",
        repo_link="https://github.com/getsentry/test-repo",
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("owner-repo-abc123/README.md", "hello")
    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        return_value=_make_urlopen_response(buf.getvalue()),
    ):
        with pytest.raises(DependencyError):
            _fetch_dependency(dep, str(tmp_path / "dest"))


def test_fetch_dependency_non_github_url(tmp_path: Path) -> None:
    dep = RemoteConfig(
        repo_name="test-repo",
        branch="main",
        repo_link="file:///path/to/repo",
    )
    with pytest.raises(DependencyError):
        _fetch_dependency(dep, str(tmp_path / "dest"))


def test_verify_local_dependencies_no_dependencies() -> None:
    assert verify_local_dependencies([])


def test_verify_local_dependencies_no_remote_dependencies() -> None:
    dependency = Dependency(
        description="Test dependency",
        dependency_type=DependencyType.COMPOSE,
    )
    assert verify_local_dependencies([dependency])


def test_verify_local_dependencies_with_remote_dependencies() -> None:
    remote_config = RemoteConfig(
        repo_name="test-repo",
        branch="main",
        repo_link="https://github.com/getsentry/test-repo",
    )
    dependency = Dependency(
        description="Test dependency",
        remote=remote_config,
        dependency_type=DependencyType.COMPOSE,
    )
    assert not verify_local_dependencies([dependency])

    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        return_value=_make_urlopen_response(_make_zip_bytes(BASIC_SERVICE_CONFIG)),
    ):
        install_dependency(remote_config)

    assert verify_local_dependencies([dependency])


def test_get_installed_remote_dependencies_empty() -> None:
    assert get_installed_remote_dependencies(dependencies=[]) == set()


def test_get_installed_remote_dependencies_single_dep_not_installed() -> None:
    mock_dependency = Dependency(
        description="test repo",
        remote=RemoteConfig(
            repo_name="test-repo",
            branch="main",
            repo_link="https://github.com/getsentry/test-repo",
        ),
        dependency_type=DependencyType.SERVICE,
    )
    with pytest.raises(DependencyNotInstalledError):
        get_installed_remote_dependencies(dependencies=[mock_dependency])


def test_get_installed_remote_dependencies_single_dep_installed() -> None:
    mock_dependency = Dependency(
        description="test repo",
        remote=RemoteConfig(
            repo_name="test-repo",
            branch="main",
            repo_link="https://github.com/getsentry/test-repo",
        ),
        dependency_type=DependencyType.SERVICE,
    )
    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        return_value=_make_urlopen_response(_make_zip_bytes(BASIC_SERVICE_CONFIG)),
    ):
        installed_initial = install_dependencies([mock_dependency])
    installed = get_installed_remote_dependencies(dependencies=[mock_dependency])
    assert installed == installed_initial
    assert installed == {
        InstalledRemoteDependency(
            service_name="basic",
            repo_path=str(
                Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR)
                / DEPENDENCY_CONFIG_VERSION
                / "test-repo"
            ),
        )
    }


def test_get_installed_remote_dependencies_does_not_return_unnecessary_dependencies() -> (
    None
):
    """Cached traversal only returns nested deps in the active mode."""
    repo_a_config = {
        "x-sentry-service-config": {
            "version": 0.1,
            "service_name": "repo-a",
            "dependencies": {
                "repo-b": {
                    "description": "nested dependency",
                    "remote": {
                        "repo_name": "repo-b",
                        "repo_link": "https://github.com/getsentry/repo-b",
                        "branch": "main",
                    },
                },
                "unnecessary-repo": {
                    "description": "unnecessary nested dependency",
                    "remote": {
                        "repo_name": "unnecessary-repo",
                        "repo_link": "invalid-link",
                        "branch": "main",
                    },
                },
            },
            "modes": {"default": ["repo-b"], "other": ["unnecessary-repo"]},
        },
    }

    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        side_effect=_url_dispatch(
            {
                "repo-a": _make_zip_bytes(repo_a_config),
                "repo-b": _make_zip_bytes(BASIC_SERVICE_CONFIG),
            }
        ),
    ):
        install_dependency(
            RemoteConfig(
                repo_name="repo-a",
                branch="main",
                repo_link="https://github.com/getsentry/repo-a",
            )
        )

        installed = get_installed_remote_dependencies(
            dependencies=[
                Dependency(
                    description="test repo",
                    remote=RemoteConfig(
                        repo_name="repo-a",
                        branch="main",
                        repo_link="https://github.com/getsentry/repo-a",
                    ),
                    dependency_type=DependencyType.SERVICE,
                )
            ]
        )

    assert installed == {
        InstalledRemoteDependency(
            service_name="repo-a",
            repo_path=str(
                Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR)
                / DEPENDENCY_CONFIG_VERSION
                / "repo-a"
            ),
        ),
        InstalledRemoteDependency(
            service_name="basic",
            repo_path=str(
                Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR)
                / DEPENDENCY_CONFIG_VERSION
                / "repo-b"
            ),
        ),
    }


def test_install_dependency_invalid_repo() -> None:
    remote_config = RemoteConfig(
        repo_name="test-repo", branch="main", repo_link="invalid-link"
    )
    with pytest.raises(DependencyError):
        install_dependency(remote_config)


def test_install_dependency_network_error() -> None:
    mock_dependency = RemoteConfig(
        repo_name="test-repo",
        branch="main",
        repo_link="https://github.com/getsentry/test-repo",
    )
    with (
        mock.patch("devservices.utils.retry.time.sleep"),
        mock.patch(
            "devservices.utils.dependencies.urllib.request.urlopen",
            side_effect=urllib.error.URLError("network unreachable"),
        ),
        pytest.raises(DependencyError),
    ):
        install_dependency(mock_dependency)


def test_install_dependency_basic() -> None:
    mock_dependency = RemoteConfig(
        repo_name="test-repo",
        branch="main",
        repo_link="https://github.com/getsentry/test-repo",
    )

    assert not (
        Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR)
        / DEPENDENCY_CONFIG_VERSION
        / "test-repo"
        / DEVSERVICES_DIR_NAME
        / CONFIG_FILE_NAME
    ).exists()

    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        return_value=_make_urlopen_response(_make_zip_bytes(BASIC_SERVICE_CONFIG)),
    ):
        install_dependency(mock_dependency)

    # Files outside devservices/ must not be extracted
    assert not (
        Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR)
        / DEPENDENCY_CONFIG_VERSION
        / "test-repo"
        / "README.md"
    ).exists()

    assert (
        Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR)
        / DEPENDENCY_CONFIG_VERSION
        / "test-repo"
        / DEVSERVICES_DIR_NAME
        / CONFIG_FILE_NAME
    ).exists()


def test_install_dependency_basic_with_update() -> None:
    mock_dependency = RemoteConfig(
        repo_name="test-repo",
        branch="main",
        repo_link="https://github.com/getsentry/test-repo",
    )
    config_v1 = dict(BASIC_SERVICE_CONFIG)
    config_v2 = {
        "x-sentry-service-config": {
            "version": 0.1,
            "service_name": "basic",
            "dependencies": {},
            "modes": {"default": []},
            "extra": "added-in-v2",
        }
    }

    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        side_effect=[
            _make_urlopen_response(_make_zip_bytes(config_v1)),
            _make_urlopen_response(_make_zip_bytes(config_v2)),
        ],
    ):
        install_dependency(mock_dependency)
        config_path = (
            Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR)
            / DEPENDENCY_CONFIG_VERSION
            / "test-repo"
            / DEVSERVICES_DIR_NAME
            / CONFIG_FILE_NAME
        )
        assert config_path.exists()
        first_content = config_path.read_text()

        install_dependency(mock_dependency)
        second_content = config_path.read_text()

    assert first_content != second_content
    assert "added-in-v2" in second_content


def test_install_dependency_basic_with_new_file() -> None:
    mock_dependency = RemoteConfig(
        repo_name="test-repo",
        branch="main",
        repo_link="https://github.com/getsentry/test-repo",
    )
    zip_v1 = _make_zip_bytes(BASIC_SERVICE_CONFIG)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "owner-repo-abc123/devservices/config.yml",
            yaml.dump(BASIC_SERVICE_CONFIG),
        )
        zf.writestr("owner-repo-abc123/devservices/extra.yml", "extra: true\n")
    zip_v2 = buf.getvalue()

    dest = (
        Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR)
        / DEPENDENCY_CONFIG_VERSION
        / "test-repo"
        / DEVSERVICES_DIR_NAME
    )

    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        side_effect=[
            _make_urlopen_response(zip_v1),
            _make_urlopen_response(zip_v2),
        ],
    ):
        install_dependency(mock_dependency)
        assert not (dest / "extra.yml").exists()

        install_dependency(mock_dependency)
        assert (dest / CONFIG_FILE_NAME).exists()
        assert (dest / "extra.yml").exists()


def test_install_dependency_basic_with_existing_dir() -> None:
    mock_dependency = RemoteConfig(
        repo_name="test-repo",
        branch="main",
        repo_link="https://github.com/getsentry/test-repo",
    )

    # Pre-create the destination with a stale file
    dependency_dir = (
        Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR)
        / DEPENDENCY_CONFIG_VERSION
        / "test-repo"
    )
    dependency_dir.mkdir(parents=True, exist_ok=True)
    (dependency_dir / "existing-file.txt").touch()

    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        return_value=_make_urlopen_response(_make_zip_bytes(BASIC_SERVICE_CONFIG)),
    ):
        install_dependency(mock_dependency)

    assert not (dependency_dir / "existing-file.txt").exists()
    assert (dependency_dir / DEVSERVICES_DIR_NAME / CONFIG_FILE_NAME).exists()


def test_install_dependency_basic_with_existing_invalid_dir() -> None:
    mock_dependency = RemoteConfig(
        repo_name="test-repo",
        branch="main",
        repo_link="https://github.com/getsentry/test-repo",
    )

    dependency_dir = (
        Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR)
        / DEPENDENCY_CONFIG_VERSION
        / "test-repo"
    )
    dependency_dir.mkdir(parents=True, exist_ok=True)
    (dependency_dir / ".git").mkdir()
    (dependency_dir / "existing-file.txt").touch()

    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        return_value=_make_urlopen_response(_make_zip_bytes(BASIC_SERVICE_CONFIG)),
    ):
        install_dependency(mock_dependency)

    assert (dependency_dir / DEVSERVICES_DIR_NAME / CONFIG_FILE_NAME).exists()


def test_install_dependency_basic_with_overwrite() -> None:
    """A second install overwrites any local edits to the destination."""
    mock_dependency = RemoteConfig(
        repo_name="test-repo",
        branch="main",
        repo_link="https://github.com/getsentry/test-repo",
    )
    zip_bytes = _make_zip_bytes(BASIC_SERVICE_CONFIG)
    config_path = (
        Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR)
        / DEPENDENCY_CONFIG_VERSION
        / "test-repo"
        / DEVSERVICES_DIR_NAME
        / CONFIG_FILE_NAME
    )

    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        return_value=_make_urlopen_response(zip_bytes),
    ):
        install_dependency(mock_dependency)
        original = config_path.read_text()

        # Tamper with the installed file
        config_path.write_text(original + "\nlocal_edit: true")

        install_dependency(mock_dependency)

    assert config_path.read_text() == original


def test_install_dependency_basic_noop_reinstall() -> None:
    mock_dependency = RemoteConfig(
        repo_name="test-repo",
        branch="main",
        repo_link="https://github.com/getsentry/test-repo",
    )
    zip_bytes = _make_zip_bytes(BASIC_SERVICE_CONFIG)
    config_path = (
        Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR)
        / DEPENDENCY_CONFIG_VERSION
        / "test-repo"
        / DEVSERVICES_DIR_NAME
        / CONFIG_FILE_NAME
    )

    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        return_value=_make_urlopen_response(zip_bytes),
    ):
        install_dependency(mock_dependency)
        assert config_path.exists()
        install_dependency(mock_dependency)
        assert config_path.exists()


def test_install_dependency_nested_dependency() -> None:
    main_config = {
        "x-sentry-service-config": {
            "version": 0.1,
            "service_name": "complex",
            "dependencies": {
                "nested-repo": {
                    "description": "nested dependency",
                    "remote": {
                        "repo_name": "nested-repo",
                        "repo_link": "https://github.com/getsentry/nested-repo",
                        "branch": "main",
                    },
                }
            },
            "modes": {"default": ["nested-repo"]},
        }
    }
    main_zip = _make_zip_bytes(main_config)
    nested_zip = _make_zip_bytes(BASIC_SERVICE_CONFIG)

    main_repo_dependency = RemoteConfig(
        repo_name="main-repo",
        branch="main",
        repo_link="https://github.com/getsentry/main-repo",
    )

    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        side_effect=_url_dispatch({"main-repo": main_zip, "nested-repo": nested_zip}),
    ):
        installed = install_dependency(main_repo_dependency)

    assert installed == {
        InstalledRemoteDependency(
            service_name="basic",
            repo_path=str(
                Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR)
                / DEPENDENCY_CONFIG_VERSION
                / "nested-repo"
            ),
        ),
        InstalledRemoteDependency(
            service_name="complex",
            repo_path=str(
                Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR)
                / DEPENDENCY_CONFIG_VERSION
                / "main-repo"
            ),
        ),
    }

    assert (
        Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR)
        / DEPENDENCY_CONFIG_VERSION
        / "main-repo"
        / DEVSERVICES_DIR_NAME
        / CONFIG_FILE_NAME
    ).exists()
    assert (
        Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR)
        / DEPENDENCY_CONFIG_VERSION
        / "nested-repo"
        / DEVSERVICES_DIR_NAME
        / CONFIG_FILE_NAME
    ).exists()


def test_install_dependency_nested_dependency_missing_nested_dependency() -> None:
    main_config = {
        "x-sentry-service-config": {
            "version": 0.1,
            "service_name": "complex",
            "dependencies": {
                "nested-repo": {
                    "description": "nested dependency",
                    "remote": {
                        "repo_name": "nested-repo",
                        "repo_link": "invalid-link",
                        "branch": "main",
                    },
                }
            },
            "modes": {"default": ["nested-repo"]},
        }
    }

    main_repo_dependency = RemoteConfig(
        repo_name="main-repo",
        branch="main",
        repo_link="https://github.com/getsentry/main-repo",
    )

    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        return_value=_make_urlopen_response(_make_zip_bytes(main_config)),
    ):
        with pytest.raises(DependencyError):
            install_dependency(main_repo_dependency)


def test_install_dependency_does_not_install_unnecessary_dependencies() -> None:
    """Installing a dependency only pulls in nested deps in the active mode."""
    repo_a_config = {
        "x-sentry-service-config": {
            "version": 0.1,
            "service_name": "repo-a",
            "dependencies": {
                "repo-b": {
                    "description": "nested dependency",
                    "remote": {
                        "repo_name": "repo-b",
                        "repo_link": "https://github.com/getsentry/repo-b",
                        "branch": "main",
                    },
                },
                "unnecessary-repo": {
                    "description": "unnecessary nested dependency",
                    "remote": {
                        "repo_name": "unnecessary-repo",
                        "repo_link": "invalid-link",
                        "branch": "main",
                    },
                },
            },
            "modes": {"default": ["repo-b"], "other": ["unnecessary-repo"]},
        },
    }

    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        side_effect=_url_dispatch(
            {
                "repo-a": _make_zip_bytes(repo_a_config),
                "repo-b": _make_zip_bytes(BASIC_SERVICE_CONFIG),
            }
        ),
    ):
        installed = install_dependency(
            RemoteConfig(
                repo_name="repo-a",
                branch="main",
                repo_link="https://github.com/getsentry/repo-a",
            )
        )

    assert installed == {
        InstalledRemoteDependency(
            service_name="repo-a",
            repo_path=str(
                Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR)
                / DEPENDENCY_CONFIG_VERSION
                / "repo-a"
            ),
        ),
        InstalledRemoteDependency(
            service_name="basic",
            repo_path=str(
                Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR)
                / DEPENDENCY_CONFIG_VERSION
                / "repo-b"
            ),
        ),
    }


def test_install_dependency_invalid_mode() -> None:
    """Installing with an invalid mode raises ModeDoesNotExistError."""
    repo_a_config = {
        "x-sentry-service-config": {
            "version": 0.1,
            "service_name": "repo-a",
            "dependencies": {
                "repo-b": {
                    "description": "nested dependency",
                    "remote": {
                        "repo_name": "repo-b",
                        "repo_link": "https://github.com/getsentry/repo-b",
                        "branch": "main",
                    },
                },
            },
            "modes": {"default": ["repo-b"]},
        },
    }

    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        return_value=_make_urlopen_response(_make_zip_bytes(repo_a_config)),
    ):
        with pytest.raises(ModeDoesNotExistError):
            install_dependency(
                RemoteConfig(
                    repo_name="repo-a",
                    branch="main",
                    repo_link="https://github.com/getsentry/repo-a",
                    mode="invalid-mode",
                )
            )


def test_install_dependency_invalid_nested_dependency() -> None:
    """Installing a dependency whose nested dep has an invalid config raises InvalidDependencyConfigError."""
    repo_a_config = {
        "x-sentry-service-config": {
            "version": 0.1,
            "service_name": "repo-a",
            "dependencies": {
                "repo-c": {
                    "description": "nested dependency",
                    "remote": {
                        "repo_name": "repo-c",
                        "repo_link": "https://github.com/getsentry/repo-c",
                        "branch": "main",
                    },
                },
            },
            "modes": {"default": ["repo-c"]},
        }
    }

    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        side_effect=_url_dispatch(
            {
                "repo-a": _make_zip_bytes(repo_a_config),
                "repo-c": _make_zip_bytes(INVALID_SERVICE_CONFIG_YAML),
            }
        ),
    ):
        with pytest.raises(InvalidDependencyConfigError):
            install_dependency(
                RemoteConfig(
                    repo_name="repo-a",
                    branch="main",
                    repo_link="https://github.com/getsentry/repo-a",
                )
            )


def test_install_dependencies_nested_dependency_file_contention() -> None:
    """Concurrent installs of repos sharing a nested dep succeed without corruption."""
    shared_config = BASIC_SERVICE_CONFIG
    repo_a_config = {
        "x-sentry-service-config": {
            "version": 0.1,
            "service_name": "repo-a",
            "dependencies": {
                "repo-c": {
                    "description": "nested dependency",
                    "remote": {
                        "repo_name": "repo-c",
                        "repo_link": "https://github.com/getsentry/repo-c",
                        "branch": "main",
                    },
                },
            },
            "modes": {"default": ["repo-c"]},
        }
    }
    repo_b_config = {
        "x-sentry-service-config": {
            "version": 0.1,
            "service_name": "repo-b",
            "dependencies": {
                "repo-c": {
                    "description": "nested dependency",
                    "remote": {
                        "repo_name": "repo-c",
                        "repo_link": "https://github.com/getsentry/repo-c.git",
                        "branch": "main",
                    },
                },
            },
            "modes": {"default": ["repo-c"]},
        }
    }

    repo_a_dep = Dependency(
        description="repo a",
        remote=RemoteConfig(
            repo_name="repo-a",
            branch="main",
            repo_link="https://github.com/getsentry/repo-a",
        ),
        dependency_type=DependencyType.SERVICE,
    )
    repo_b_dep = Dependency(
        description="repo b",
        remote=RemoteConfig(
            repo_name="repo-b",
            branch="main",
            repo_link="https://github.com/getsentry/repo-b",
        ),
        dependency_type=DependencyType.SERVICE,
    )

    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        side_effect=_url_dispatch(
            {
                "repo-a": _make_zip_bytes(repo_a_config),
                "repo-b": _make_zip_bytes(repo_b_config),
                "repo-c": _make_zip_bytes(shared_config),
            }
        ),
    ) as mock_urlopen:
        installed = install_dependencies([repo_a_dep, repo_b_dep])

    # The shared repo-c is fetched once, not once per repo that needs it
    fetched_urls = [call.args[0].full_url for call in mock_urlopen.call_args_list]
    assert sorted(fetched_urls) == [
        f"https://api.github.com/repos/getsentry/{repo}/zipball/main"
        for repo in ("repo-a", "repo-b", "repo-c")
    ]

    assert installed == {
        InstalledRemoteDependency(
            service_name="repo-a",
            repo_path=str(
                Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR)
                / DEPENDENCY_CONFIG_VERSION
                / "repo-a"
            ),
        ),
        InstalledRemoteDependency(
            service_name="repo-b",
            repo_path=str(
                Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR)
                / DEPENDENCY_CONFIG_VERSION
                / "repo-b"
            ),
        ),
        InstalledRemoteDependency(
            service_name="basic",
            repo_path=str(
                Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR)
                / DEPENDENCY_CONFIG_VERSION
                / "repo-c"
            ),
        ),
    }

    for repo_name in ("repo-a", "repo-b", "repo-c"):
        assert (
            Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR)
            / DEPENDENCY_CONFIG_VERSION
            / repo_name
            / DEVSERVICES_DIR_NAME
            / CONFIG_FILE_NAME
        ).exists()


@mock.patch(
    "devservices.utils.dependencies.get_active_service_names",
    return_value={"service-1", "service-2"},
)
@mock.patch(
    "devservices.utils.dependencies.get_installed_remote_dependencies",
    return_value=set(),
)
@mock.patch(
    "devservices.utils.dependencies.find_service_by_name",
    return_value=Service(
        name="service-3",
        repo_path="/path/to/service-3",
        config=ServiceConfig(
            version=0.1,
            service_name="service-3",
            dependencies={},
            modes={"default": []},
        ),
    ),
)
@pytest.mark.parametrize("exclude_local", [True, False])
def test_get_non_shared_remote_dependencies_no_shared_dependencies(
    mock_find_matching_service: mock.Mock,
    mock_get_installed_remote_dependencies: mock.Mock,
    mock_get_active_service_names: mock.Mock,
    exclude_local: bool,
) -> None:
    """
    Test that in the case no shared dependencies are present, the list of non-shared remote dependencies
    should be the same, regardless of the exclude_local flag.
    """
    state = State()
    state.update_service_entry("service-1", "default", StateTables.STARTED_SERVICES)
    state.update_service_entry("service-2", "default", StateTables.STARTED_SERVICES)
    service_to_stop = Service(
        name="service-1",
        repo_path="/path/to/service-1",
        config=ServiceConfig(
            version=0.1,
            service_name="service-1",
            dependencies={
                "dependency-1": Dependency(
                    description="dependency-1",
                    remote=RemoteConfig(
                        repo_name="dependency-1",
                        repo_link="file://path/to/dependency-1",
                        branch="main",
                    ),
                    dependency_type=DependencyType.SERVICE,
                )
            },
            modes={"default": ["dependency-1"]},
        ),
    )
    non_shared_remote_dependencies = get_non_shared_remote_dependencies(
        service_to_stop,
        {
            InstalledRemoteDependency(
                service_name="dependency-1",
                repo_path="/path/to/dependency-1",
                mode="default",
            )
        },
        exclude_local=exclude_local,
    )
    assert len(non_shared_remote_dependencies) == 1
    assert non_shared_remote_dependencies == {
        InstalledRemoteDependency(
            service_name="dependency-1",
            repo_path="/path/to/dependency-1",
            mode="default",
        )
    }


@mock.patch(
    "devservices.utils.dependencies.get_active_service_names",
    return_value={"service-1", "service-2"},
)
@mock.patch(
    "devservices.utils.dependencies.get_installed_remote_dependencies",
    return_value={
        InstalledRemoteDependency(
            service_name="dependency-1",
            repo_path="/path/to/dependency-1",
            mode="default",
        )
    },
)
@mock.patch(
    "devservices.utils.dependencies.find_service_by_name",
    return_value=Service(
        name="service-2",
        repo_path="/path/to/service-2",
        config=ServiceConfig(
            version=0.1,
            service_name="service-2",
            dependencies={
                "dependency-1": Dependency(
                    description="dependency-1",
                    remote=RemoteConfig(
                        repo_name="dependency-1",
                        repo_link="file://path/to/dependency-1",
                        branch="main",
                    ),
                    dependency_type=DependencyType.SERVICE,
                )
            },
            modes={"default": ["dependency-1"]},
        ),
    ),
)
@pytest.mark.parametrize("exclude_local", [True, False])
def test_get_non_shared_remote_dependencies_shared_dependencies(
    mock_find_matching_service: mock.Mock,
    mock_get_installed_remote_dependencies: mock.Mock,
    mock_get_active_service_names: mock.Mock,
    exclude_local: bool,
) -> None:
    """
    Test that when a dependency is shared with another running service,
    it should not be included in the list of non-shared remote dependencies.
    """
    state = State()
    state.update_service_entry("service-1", "default", StateTables.STARTED_SERVICES)
    state.update_service_entry("service-2", "default", StateTables.STARTED_SERVICES)
    service_to_stop = Service(
        name="service-1",
        repo_path="/path/to/service-1",
        config=ServiceConfig(
            version=0.1,
            service_name="service-1",
            dependencies={
                "dependency-1": Dependency(
                    description="dependency-1",
                    remote=RemoteConfig(
                        repo_name="dependency-1",
                        repo_link="file://path/to/dependency-1",
                        branch="main",
                    ),
                    dependency_type=DependencyType.SERVICE,
                )
            },
            modes={"default": ["dependency-1"]},
        ),
    )
    non_shared_remote_dependencies = get_non_shared_remote_dependencies(
        service_to_stop,
        {
            InstalledRemoteDependency(
                service_name="dependency-1",
                repo_path="/path/to/dependency-1",
                mode="default",
            )
        },
        exclude_local=exclude_local,
    )
    assert len(non_shared_remote_dependencies) == 0
    mock_find_matching_service.assert_called_once_with("service-2")
    mock_get_installed_remote_dependencies.assert_called_once_with(
        [
            Dependency(
                description="dependency-1",
                remote=RemoteConfig(
                    repo_name="dependency-1",
                    repo_link="file://path/to/dependency-1",
                    branch="main",
                ),
                dependency_type=DependencyType.SERVICE,
            )
        ]
    )


# Implies that dependency-3 depends on dependency-1
@mock.patch(
    "devservices.utils.dependencies.get_active_service_names",
    return_value={"service-1", "service-2"},
)
@mock.patch(
    "devservices.utils.dependencies.get_installed_remote_dependencies",
    return_value={
        InstalledRemoteDependency(
            service_name="dependency-1",
            repo_path="/path/to/dependency-1",
            mode="default",
        )
    },
)
@mock.patch(
    "devservices.utils.dependencies.find_service_by_name",
    return_value=Service(
        name="service-2",
        repo_path="/path/to/service-2",
        config=ServiceConfig(
            version=0.1,
            service_name="service-2",
            dependencies={
                "dependency-3": Dependency(
                    description="dependency-3",
                    remote=RemoteConfig(
                        repo_name="dependency-3",
                        repo_link="file://path/to/dependency-3",
                        branch="main",
                    ),
                    dependency_type=DependencyType.SERVICE,
                ),
                "dependency-4": Dependency(
                    description="dependency-4",
                    remote=RemoteConfig(
                        repo_name="dependency-4",
                        repo_link="file://path/to/dependency-4",
                        branch="main",
                    ),
                    dependency_type=DependencyType.SERVICE,
                ),
            },
            modes={"default": ["dependency-3"], "other": ["dependency-4"]},
        ),
    ),
)
@pytest.mark.parametrize("exclude_local", [True, False])
def test_get_non_shared_remote_dependencies_nested_shared_dependencies(
    mock_find_matching_service: mock.Mock,
    mock_get_installed_remote_dependencies: mock.Mock,
    mock_get_active_service_names: mock.Mock,
    exclude_local: bool,
) -> None:
    """
    Test that when service-2 depends on dependency-3, which in turn depends on dependency-1,
    dependency-1 should be considered shared between service-1 and service-2, while dependency-2
    remains non-shared, regardless of the exclude_local flag since nothing is using a local runtime.
    """
    state = State()
    state.update_service_entry("service-1", "default", StateTables.STARTED_SERVICES)
    state.update_service_entry("service-2", "default", StateTables.STARTED_SERVICES)
    service_to_stop = Service(
        name="service-1",
        repo_path="/path/to/service-1",
        config=ServiceConfig(
            version=0.1,
            service_name="service-1",
            dependencies={
                "dependency-1": Dependency(
                    description="dependency-1",
                    remote=RemoteConfig(
                        repo_name="dependency-1",
                        repo_link="file://path/to/dependency-1",
                        branch="main",
                    ),
                    dependency_type=DependencyType.SERVICE,
                ),
                "dependency-2": Dependency(
                    description="dependency-2",
                    remote=RemoteConfig(
                        repo_name="dependency-2",
                        repo_link="file://path/to/dependency-2",
                        branch="main",
                    ),
                    dependency_type=DependencyType.SERVICE,
                ),
            },
            modes={"default": ["dependency-1", "dependency-2"]},
        ),
    )
    non_shared_remote_dependencies = get_non_shared_remote_dependencies(
        service_to_stop,
        {
            InstalledRemoteDependency(
                service_name="dependency-1",
                repo_path="/path/to/dependency-1",
                mode="default",
            ),
            InstalledRemoteDependency(
                service_name="dependency-2",
                repo_path="/path/to/dependency-2",
                mode="default",
            ),
        },
        exclude_local=exclude_local,
    )
    assert non_shared_remote_dependencies == {
        InstalledRemoteDependency(
            service_name="dependency-2",
            repo_path="/path/to/dependency-2",
            mode="default",
        )
    }
    mock_find_matching_service.assert_called_once_with("service-2")
    # dependency-4 is not in the active mode so it should not be passed to get_installed_remote_dependencies
    mock_get_installed_remote_dependencies.assert_called_once_with(
        [
            Dependency(
                description="dependency-3",
                remote=RemoteConfig(
                    repo_name="dependency-3",
                    repo_link="file://path/to/dependency-3",
                    branch="main",
                ),
                dependency_type=DependencyType.SERVICE,
            )
        ]
    )


@mock.patch(
    "devservices.utils.dependencies.get_active_service_names",
    return_value={"service-1", "service-2"},
)
@mock.patch(
    "devservices.utils.dependencies.get_installed_remote_dependencies",
    return_value=set(),
)
@mock.patch(
    "devservices.utils.dependencies.find_service_by_name",
    return_value=Service(
        name="service-2",
        repo_path="/path/to/service-2",
        config=ServiceConfig(
            version=0.1,
            service_name="service-2",
            dependencies={
                "dependency-3": Dependency(
                    description="dependency-3",
                    remote=RemoteConfig(
                        repo_name="dependency-3",
                        repo_link="file://path/to/dependency-3",
                        branch="main",
                    ),
                    dependency_type=DependencyType.SERVICE,
                ),
            },
            modes={"default": ["dependency-3"]},
        ),
    ),
)
@pytest.mark.parametrize("exclude_local", [True, False])
def test_get_non_shared_remote_dependencies_with_local_runtime_dependency(
    mock_find_matching_service: mock.Mock,
    mock_get_installed_remote_dependencies: mock.Mock,
    mock_get_active_service_names: mock.Mock,
    exclude_local: bool,
) -> None:
    """
    Test that depending on the exclude_local flag, a service with a local runtime dependency
    should or should not be included in the list of non-shared remote dependencies.
    """
    state = State()
    state.update_service_entry("service-1", "default", StateTables.STARTED_SERVICES)
    state.update_service_entry("service-2", "default", StateTables.STARTED_SERVICES)
    state.update_service_runtime("service-2", ServiceRuntime.LOCAL)
    service_to_stop = Service(
        name="service-1",
        repo_path="/path/to/service-1",
        config=ServiceConfig(
            version=0.1,
            service_name="service-1",
            dependencies={
                "dependency-1": Dependency(
                    description="dependency-1",
                    remote=RemoteConfig(
                        repo_name="dependency-1",
                        repo_link="file://path/to/dependency-1",
                        branch="main",
                    ),
                    dependency_type=DependencyType.SERVICE,
                ),
                "service-2": Dependency(
                    description="service-2",
                    remote=RemoteConfig(
                        repo_name="service-2",
                        repo_link="file://path/to/service-2",
                        branch="main",
                    ),
                    dependency_type=DependencyType.SERVICE,
                ),
            },
            modes={"default": ["dependency-1", "service-2"]},
        ),
    )
    non_shared_remote_dependencies = get_non_shared_remote_dependencies(
        service_to_stop,
        {
            InstalledRemoteDependency(
                service_name="dependency-1",
                repo_path="/path/to/dependency-1",
                mode="default",
            ),
            InstalledRemoteDependency(
                service_name="service-2",
                repo_path="/path/to/service-2",
                mode="default",
            ),
        },
        exclude_local=exclude_local,
    )
    # If exclude_local is True, service-2 is excluded from non-shared deps because it
    # is running with a local runtime and is depended upon by service-1.
    if exclude_local:
        assert non_shared_remote_dependencies == {
            InstalledRemoteDependency(
                service_name="dependency-1",
                repo_path="/path/to/dependency-1",
                mode="default",
            )
        }
    else:
        assert non_shared_remote_dependencies == {
            InstalledRemoteDependency(
                service_name="dependency-1",
                repo_path="/path/to/dependency-1",
                mode="default",
            ),
            InstalledRemoteDependency(
                service_name="service-2",
                repo_path="/path/to/service-2",
                mode="default",
            ),
        }


@mock.patch("devservices.utils.dependencies.install_dependencies", return_value=[])
def test_install_and_verify_dependencies_simple(
    mock_install_dependencies: mock.Mock, tmp_path: Path
) -> None:
    service = Service(
        name="test-service",
        repo_path="/path/to/test-service",
        config=ServiceConfig(
            version=0.1,
            service_name="test-service",
            dependencies={
                "dependency-1": Dependency(
                    description="dependency-1",
                    remote=RemoteConfig(
                        repo_name="dependency-1",
                        repo_link="file://path/to/dependency-1",
                        branch="main",
                    ),
                    dependency_type=DependencyType.SERVICE,
                ),
                "dependency-2": Dependency(
                    description="dependency-2",
                    remote=RemoteConfig(
                        repo_name="dependency-2",
                        repo_link="file://path/to/dependency-2",
                        branch="main",
                    ),
                    dependency_type=DependencyType.SERVICE,
                ),
            },
            modes={"default": ["dependency-1", "dependency-2"]},
        ),
    )
    install_and_verify_dependencies(service)

    mock_install_dependencies.assert_called_once_with(
        [
            service.config.dependencies["dependency-1"],
            service.config.dependencies["dependency-2"],
        ]
    )


@mock.patch("devservices.utils.dependencies.install_dependencies", return_value=[])
def test_install_and_verify_dependencies_mode_simple(
    mock_install_dependencies: mock.Mock, tmp_path: Path
) -> None:
    service = Service(
        name="test-service",
        repo_path="/path/to/test-service",
        config=ServiceConfig(
            version=0.1,
            service_name="test-service",
            dependencies={
                "dependency-1": Dependency(
                    description="dependency-1",
                    remote=RemoteConfig(
                        repo_name="dependency-1",
                        repo_link="file://path/to/dependency-1",
                        branch="main",
                    ),
                    dependency_type=DependencyType.SERVICE,
                ),
                "dependency-2": Dependency(
                    description="dependency-2",
                    remote=RemoteConfig(
                        repo_name="dependency-2",
                        repo_link="file://path/to/dependency-2",
                        branch="main",
                    ),
                    dependency_type=DependencyType.SERVICE,
                ),
            },
            modes={
                "default": ["dependency-1", "dependency-2"],
                "test": ["dependency-1"],
            },
        ),
    )
    install_and_verify_dependencies(service, modes=["test"])

    mock_install_dependencies.assert_called_once_with(
        [service.config.dependencies["dependency-1"]]
    )


def test_install_and_verify_dependencies_mode_does_not_exist(tmp_path: Path) -> None:
    service = Service(
        name="test-service",
        repo_path="/path/to/test-service",
        config=ServiceConfig(
            version=0.1,
            service_name="test-service",
            dependencies={
                "dependency-1": Dependency(
                    description="dependency-1",
                    remote=RemoteConfig(
                        repo_name="dependency-1",
                        repo_link="file://path/to/dependency-1",
                        branch="main",
                    ),
                    dependency_type=DependencyType.SERVICE,
                ),
                "dependency-2": Dependency(
                    description="dependency-2",
                    remote=RemoteConfig(
                        repo_name="dependency-2",
                        repo_link="file://path/to/dependency-2",
                        branch="main",
                    ),
                    dependency_type=DependencyType.SERVICE,
                ),
            },
            modes={"default": ["dependency-1", "dependency-2"]},
        ),
    )
    with pytest.raises(ModeDoesNotExistError):
        install_and_verify_dependencies(service, modes=["unknown-mode"])


def test_construct_dependency_graph_simple() -> None:
    dependency_service_config = {
        "x-sentry-service-config": {
            "version": 0.1,
            "service_name": "dependency-1",
            "dependencies": {
                "dependency-1": {
                    "description": "dependency-1",
                },
            },
            "modes": {"default": ["dependency-1"]},
        },
        "services": {
            "dependency-1": {
                "image": "dependency-1",
            },
        },
    }
    service = Service(
        name="test-service",
        repo_path="/path/to/test-service",
        config=ServiceConfig(
            version=0.1,
            service_name="test-service",
            dependencies={
                "dependency-1": Dependency(
                    description="dependency-1",
                    remote=RemoteConfig(
                        repo_name="dependency-1",
                        repo_link="https://github.com/getsentry/dependency-1",
                        branch="main",
                    ),
                    dependency_type=DependencyType.SERVICE,
                ),
            },
            modes={"default": ["dependency-1"]},
        ),
    )

    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        return_value=_make_urlopen_response(_make_zip_bytes(dependency_service_config)),
    ):
        install_and_verify_dependencies(service)

    dependency_graph = construct_dependency_graph(service, ["default"])
    assert dependency_graph.graph == {
        DependencyNode(
            name="dependency-1", dependency_type=DependencyType.COMPOSE
        ): set(),
        DependencyNode(name="dependency-1", dependency_type=DependencyType.SERVICE): {
            DependencyNode(name="dependency-1", dependency_type=DependencyType.COMPOSE)
        },
        DependencyNode(name="test-service", dependency_type=DependencyType.SERVICE): {
            DependencyNode(name="dependency-1", dependency_type=DependencyType.SERVICE)
        },
    }

    assert dependency_graph.get_starting_order() == [
        DependencyNode(name="dependency-1", dependency_type=DependencyType.COMPOSE),
        DependencyNode(name="dependency-1", dependency_type=DependencyType.SERVICE),
        DependencyNode(name="test-service", dependency_type=DependencyType.SERVICE),
    ]


def test_construct_dependency_graph_one_nested_dependency() -> None:
    parent_service_config = {
        "x-sentry-service-config": {
            "version": 0.1,
            "service_name": "parent-service",
            "dependencies": {
                "child-service": {
                    "description": "child-service",
                    "remote": {
                        "repo_name": "child-service",
                        "repo_link": "https://github.com/getsentry/child-service",
                        "branch": "main",
                    },
                },
                "parent-service": {
                    "description": "parent-service",
                },
            },
            "modes": {"default": ["child-service", "parent-service"]},
        },
        "services": {
            "parent-service": {
                "image": "parent-service",
            },
        },
    }
    child_service_config = {
        "x-sentry-service-config": {
            "version": 0.1,
            "service_name": "child-service",
            "dependencies": {
                "child-service": {
                    "description": "child-service",
                },
            },
            "modes": {"default": ["child-service"]},
        },
        "services": {
            "child-service": {
                "image": "child-service",
            },
        },
    }
    service = Service(
        name="grandparent-service",
        repo_path="/path/to/grandparent-service",
        config=ServiceConfig(
            version=0.1,
            service_name="grandparent-service",
            dependencies={
                "parent-service": Dependency(
                    description="parent-service",
                    remote=RemoteConfig(
                        repo_name="parent-service",
                        repo_link="https://github.com/getsentry/parent-service",
                        branch="main",
                    ),
                    dependency_type=DependencyType.SERVICE,
                ),
                "grandparent-service": Dependency(
                    description="grandparent-service",
                    dependency_type=DependencyType.COMPOSE,
                ),
            },
            modes={"default": ["parent-service", "grandparent-service"]},
        ),
    )

    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        side_effect=_url_dispatch(
            {
                "parent-service": _make_zip_bytes(parent_service_config),
                "child-service": _make_zip_bytes(child_service_config),
            }
        ),
    ):
        install_and_verify_dependencies(service)

    dependency_graph = construct_dependency_graph(service, ["default"])
    assert dependency_graph.graph == {
        DependencyNode(
            name="child-service", dependency_type=DependencyType.COMPOSE
        ): set(),
        DependencyNode(name="child-service", dependency_type=DependencyType.SERVICE): {
            DependencyNode(name="child-service", dependency_type=DependencyType.COMPOSE)
        },
        DependencyNode(
            name="parent-service", dependency_type=DependencyType.COMPOSE
        ): set(),
        DependencyNode(name="parent-service", dependency_type=DependencyType.SERVICE): {
            DependencyNode(
                name="parent-service", dependency_type=DependencyType.COMPOSE
            ),
            DependencyNode(
                name="child-service", dependency_type=DependencyType.SERVICE
            ),
        },
        DependencyNode(
            name="grandparent-service", dependency_type=DependencyType.COMPOSE
        ): set(),
        DependencyNode(
            name="grandparent-service", dependency_type=DependencyType.SERVICE
        ): {
            DependencyNode(
                name="grandparent-service", dependency_type=DependencyType.COMPOSE
            ),
            DependencyNode(
                name="parent-service", dependency_type=DependencyType.SERVICE
            ),
        },
    }

    starting_order = dependency_graph.get_starting_order()
    assert starting_order.index(
        DependencyNode(name="child-service", dependency_type=DependencyType.SERVICE)
    ) < starting_order.index(
        DependencyNode(name="parent-service", dependency_type=DependencyType.SERVICE)
    ), "Child service should come before parent service in the starting order"

    assert starting_order.index(
        DependencyNode(name="parent-service", dependency_type=DependencyType.SERVICE)
    ) < starting_order.index(
        DependencyNode(
            name="grandparent-service", dependency_type=DependencyType.SERVICE
        )
    ), "Parent service should come before grandparent service in the starting order"


def test_construct_dependency_graph_shared_dependency() -> None:
    parent_service_config = {
        "x-sentry-service-config": {
            "version": 0.1,
            "service_name": "parent-service",
            "dependencies": {
                "child-service": {
                    "description": "child-service",
                    "remote": {
                        "repo_name": "child-service",
                        "repo_link": "https://github.com/getsentry/child-service",
                        "branch": "main",
                    },
                },
                "parent-service": {
                    "description": "parent-service",
                },
            },
            "modes": {"default": ["child-service", "parent-service"]},
        },
        "services": {
            "parent-service": {
                "image": "parent-service",
            },
        },
    }
    child_service_config = {
        "x-sentry-service-config": {
            "version": 0.1,
            "service_name": "child-service",
            "dependencies": {
                "child-service": {
                    "description": "child-service",
                },
            },
            "modes": {"default": ["child-service"]},
        },
        "services": {
            "child-service": {
                "image": "child-service",
            },
        },
    }
    service = Service(
        name="grandparent-service",
        repo_path="/path/to/grandparent-service",
        config=ServiceConfig(
            version=0.1,
            service_name="grandparent-service",
            dependencies={
                "parent-service": Dependency(
                    description="parent-service",
                    remote=RemoteConfig(
                        repo_name="parent-service",
                        repo_link="https://github.com/getsentry/parent-service",
                        branch="main",
                    ),
                    dependency_type=DependencyType.SERVICE,
                ),
                "grandparent-service": Dependency(
                    description="grandparent-service",
                    dependency_type=DependencyType.COMPOSE,
                ),
                "child-service": Dependency(
                    description="child-service",
                    remote=RemoteConfig(
                        repo_name="child-service",
                        repo_link="https://github.com/getsentry/child-service",
                        branch="main",
                    ),
                    dependency_type=DependencyType.SERVICE,
                ),
            },
            modes={
                "default": ["parent-service", "grandparent-service", "child-service"],
            },
        ),
    )

    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        side_effect=_url_dispatch(
            {
                "parent-service": _make_zip_bytes(parent_service_config),
                "child-service": _make_zip_bytes(child_service_config),
            }
        ),
    ):
        install_and_verify_dependencies(service)

    dependency_graph = construct_dependency_graph(service, ["default"])
    assert dependency_graph.graph == {
        DependencyNode(
            name="child-service", dependency_type=DependencyType.COMPOSE
        ): set(),
        DependencyNode(name="child-service", dependency_type=DependencyType.SERVICE): {
            DependencyNode(name="child-service", dependency_type=DependencyType.COMPOSE)
        },
        DependencyNode(
            name="parent-service", dependency_type=DependencyType.COMPOSE
        ): set(),
        DependencyNode(name="parent-service", dependency_type=DependencyType.SERVICE): {
            DependencyNode(
                name="parent-service", dependency_type=DependencyType.COMPOSE
            ),
            DependencyNode(
                name="child-service", dependency_type=DependencyType.SERVICE
            ),
        },
        DependencyNode(
            name="grandparent-service", dependency_type=DependencyType.COMPOSE
        ): set(),
        DependencyNode(
            name="grandparent-service", dependency_type=DependencyType.SERVICE
        ): {
            DependencyNode(
                name="grandparent-service", dependency_type=DependencyType.COMPOSE
            ),
            DependencyNode(
                name="parent-service", dependency_type=DependencyType.SERVICE
            ),
            DependencyNode(
                name="child-service", dependency_type=DependencyType.SERVICE
            ),
        },
    }

    starting_order = dependency_graph.get_starting_order()
    assert starting_order.index(
        DependencyNode(name="child-service", dependency_type=DependencyType.SERVICE)
    ) < starting_order.index(
        DependencyNode(name="parent-service", dependency_type=DependencyType.SERVICE)
    ), "Child service should come before parent service in the starting order"

    assert starting_order.index(
        DependencyNode(name="parent-service", dependency_type=DependencyType.SERVICE)
    ) < starting_order.index(
        DependencyNode(
            name="grandparent-service", dependency_type=DependencyType.SERVICE
        )
    ), "Parent service should come before grandparent service in the starting order"


def test_construct_dependency_graph_non_self_reference() -> None:
    parent_service_config = {
        "x-sentry-service-config": {
            "version": 0.1,
            "service_name": "parent-service",
            "dependencies": {
                "child-service": {
                    "description": "child-service",
                    "remote": {
                        "repo_name": "child-service",
                        "repo_link": "https://github.com/getsentry/child-service",
                        "branch": "main",
                    },
                },
                "parent-service-container": {
                    "description": "parent-service-container",
                },
            },
            "modes": {"default": ["child-service", "parent-service-container"]},
        },
        "services": {
            "parent-service-container": {
                "image": "parent-service-container",
            },
        },
    }
    child_service_config = {
        "x-sentry-service-config": {
            "version": 0.1,
            "service_name": "child-service",
            "dependencies": {
                "child-service-container": {
                    "description": "child-service-container",
                },
            },
            "modes": {"default": ["child-service-container"]},
        },
        "services": {
            "child-service-container": {
                "image": "child-service-container",
            },
        },
    }
    service = Service(
        name="grandparent-service",
        repo_path="/path/to/grandparent-service",
        config=ServiceConfig(
            version=0.1,
            service_name="grandparent-service",
            dependencies={
                "parent-service": Dependency(
                    description="parent-service",
                    remote=RemoteConfig(
                        repo_name="parent-service",
                        repo_link="https://github.com/getsentry/parent-service",
                        branch="main",
                    ),
                    dependency_type=DependencyType.SERVICE,
                ),
                "grandparent-service-container": Dependency(
                    description="grandparent-service-container",
                    dependency_type=DependencyType.COMPOSE,
                ),
            },
            modes={"default": ["parent-service", "grandparent-service-container"]},
        ),
    )

    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        side_effect=_url_dispatch(
            {
                "parent-service": _make_zip_bytes(parent_service_config),
                "child-service": _make_zip_bytes(child_service_config),
            }
        ),
    ):
        install_and_verify_dependencies(service)

    dependency_graph = construct_dependency_graph(service, ["default"])
    assert dependency_graph.graph == {
        DependencyNode(
            name="child-service-container", dependency_type=DependencyType.COMPOSE
        ): set(),
        DependencyNode(name="child-service", dependency_type=DependencyType.SERVICE): {
            DependencyNode(
                name="child-service-container",
                dependency_type=DependencyType.COMPOSE,
            )
        },
        DependencyNode(
            name="parent-service-container", dependency_type=DependencyType.COMPOSE
        ): set(),
        DependencyNode(name="parent-service", dependency_type=DependencyType.SERVICE): {
            DependencyNode(
                name="parent-service-container",
                dependency_type=DependencyType.COMPOSE,
            ),
            DependencyNode(
                name="child-service", dependency_type=DependencyType.SERVICE
            ),
        },
        DependencyNode(
            name="grandparent-service-container",
            dependency_type=DependencyType.COMPOSE,
        ): set(),
        DependencyNode(
            name="grandparent-service", dependency_type=DependencyType.SERVICE
        ): {
            DependencyNode(
                name="grandparent-service-container",
                dependency_type=DependencyType.COMPOSE,
            ),
            DependencyNode(
                name="parent-service", dependency_type=DependencyType.SERVICE
            ),
        },
    }

    starting_order = dependency_graph.get_starting_order()
    assert starting_order.index(
        DependencyNode(name="child-service", dependency_type=DependencyType.SERVICE)
    ) < starting_order.index(
        DependencyNode(name="parent-service", dependency_type=DependencyType.SERVICE)
    ), "Child service should come before parent service in the starting order"

    assert starting_order.index(
        DependencyNode(name="parent-service", dependency_type=DependencyType.SERVICE)
    ) < starting_order.index(
        DependencyNode(
            name="grandparent-service", dependency_type=DependencyType.SERVICE
        )
    ), "Parent service should come before grandparent service in the starting order"


def test_construct_dependency_graph_complex() -> None:
    parent_service_config = {
        "x-sentry-service-config": {
            "version": 0.1,
            "service_name": "parent-service",
            "dependencies": {
                "child-service": {
                    "description": "child-service",
                    "remote": {
                        "repo_name": "child-service",
                        "repo_link": "https://github.com/getsentry/child-service",
                        "branch": "main",
                    },
                },
                "parent-service": {
                    "description": "parent-service",
                },
                "other-service": {
                    "description": "other-service",
                    "remote": {
                        "repo_name": "other-service",
                        "repo_link": "file://does-not-exist",
                        "branch": "main",
                    },
                },
            },
            "modes": {
                "default": ["child-service", "parent-service"],
                "other": ["other-service"],
            },
        },
        "services": {
            "parent-service": {
                "image": "parent-service",
            },
        },
    }
    child_service_config = {
        "x-sentry-service-config": {
            "version": 0.1,
            "service_name": "child-service",
            "dependencies": {
                "child-service": {
                    "description": "child-service",
                },
                "other-service": {
                    "description": "other-service",
                    "remote": {
                        "repo_name": "other-service",
                        "repo_link": "file://does-not-exist",
                        "branch": "main",
                    },
                },
            },
            "modes": {"default": ["child-service"], "other": ["other-service"]},
        },
        "services": {
            "child-service": {
                "image": "child-service",
            },
        },
    }
    grandparent_service_config = {
        "x-sentry-service-config": {
            "version": 0.1,
            "service_name": "grandparent-service",
            "dependencies": {
                "parent-service": {
                    "description": "parent-service",
                    "remote": {
                        "repo_name": "parent-service",
                        "repo_link": "https://github.com/getsentry/parent-service",
                        "branch": "main",
                    },
                },
                "other-service": {
                    "description": "other-service",
                    "remote": {
                        "repo_name": "other-service",
                        "repo_link": "file://does-not-exist",
                        "branch": "main",
                    },
                },
                "grandparent-service": {
                    "description": "grandparent-service",
                },
            },
            "modes": {
                "default": ["parent-service", "grandparent-service"],
                "other": ["other-service"],
            },
        },
        "services": {
            "grandparent-service": {
                "image": "grandparent-service",
            },
        },
    }
    service = Service(
        name="complex-service",
        repo_path="/path/to/complex-service",
        config=ServiceConfig(
            version=0.1,
            service_name="complex-service",
            dependencies={
                "child-service": Dependency(
                    description="child-service",
                    remote=RemoteConfig(
                        repo_name="child-service",
                        repo_link="https://github.com/getsentry/child-service",
                        branch="main",
                    ),
                    dependency_type=DependencyType.SERVICE,
                ),
                "grandparent-service": Dependency(
                    description="grandparent-service",
                    remote=RemoteConfig(
                        repo_name="grandparent-service",
                        repo_link="https://github.com/getsentry/grandparent-service",
                        branch="main",
                    ),
                    dependency_type=DependencyType.SERVICE,
                ),
                "complex-service": Dependency(
                    description="complex-service",
                    dependency_type=DependencyType.COMPOSE,
                ),
            },
            modes={
                "default": ["grandparent-service", "child-service", "complex-service"],
            },
        ),
    )

    with mock.patch(
        "devservices.utils.dependencies.urllib.request.urlopen",
        side_effect=_url_dispatch(
            {
                "parent-service": _make_zip_bytes(parent_service_config),
                "child-service": _make_zip_bytes(child_service_config),
                "grandparent-service": _make_zip_bytes(grandparent_service_config),
            }
        ),
    ):
        install_and_verify_dependencies(service)

    dependency_graph = construct_dependency_graph(service, ["default"])
    assert dependency_graph.graph == {
        DependencyNode(
            name="child-service", dependency_type=DependencyType.COMPOSE
        ): set(),
        DependencyNode(name="child-service", dependency_type=DependencyType.SERVICE): {
            DependencyNode(name="child-service", dependency_type=DependencyType.COMPOSE)
        },
        DependencyNode(
            name="parent-service", dependency_type=DependencyType.COMPOSE
        ): set(),
        DependencyNode(name="parent-service", dependency_type=DependencyType.SERVICE): {
            DependencyNode(
                name="parent-service", dependency_type=DependencyType.COMPOSE
            ),
            DependencyNode(
                name="child-service", dependency_type=DependencyType.SERVICE
            ),
        },
        DependencyNode(
            name="grandparent-service", dependency_type=DependencyType.COMPOSE
        ): set(),
        DependencyNode(
            name="grandparent-service", dependency_type=DependencyType.SERVICE
        ): {
            DependencyNode(
                name="grandparent-service", dependency_type=DependencyType.COMPOSE
            ),
            DependencyNode(
                name="parent-service", dependency_type=DependencyType.SERVICE
            ),
        },
        DependencyNode(
            name="complex-service", dependency_type=DependencyType.COMPOSE
        ): set(),
        DependencyNode(
            name="complex-service", dependency_type=DependencyType.SERVICE
        ): {
            DependencyNode(
                name="complex-service", dependency_type=DependencyType.COMPOSE
            ),
            DependencyNode(
                name="grandparent-service", dependency_type=DependencyType.SERVICE
            ),
            DependencyNode(
                name="child-service", dependency_type=DependencyType.SERVICE
            ),
        },
    }

    starting_order = dependency_graph.get_starting_order()
    assert starting_order.index(
        DependencyNode(name="child-service", dependency_type=DependencyType.SERVICE)
    ) < starting_order.index(
        DependencyNode(name="parent-service", dependency_type=DependencyType.SERVICE)
    ), "Child service should come before parent service in the starting order"

    assert starting_order.index(
        DependencyNode(name="parent-service", dependency_type=DependencyType.SERVICE)
    ) < starting_order.index(
        DependencyNode(
            name="grandparent-service", dependency_type=DependencyType.SERVICE
        )
    ), "Parent service should come before grandparent service in the starting order"

    assert starting_order.index(
        DependencyNode(name="complex-service", dependency_type=DependencyType.SERVICE)
    ) > starting_order.index(
        DependencyNode(
            name="grandparent-service", dependency_type=DependencyType.SERVICE
        )
    ), "Grandparent service should come before complex service in the starting order"


def test_get_active_service_names_removes_stale_entries(tmp_path: Path) -> None:
    """
    Test that get_active_service_names(clean_stale_entries=True) removes a service whose
    recorded repository is gone, and keeps a service with no recorded repository.
    """
    os.chdir(tmp_path)
    state = State()
    state.update_service_entry(
        "unresolved-service", "default", StateTables.STARTED_SERVICES
    )
    state.update_service_entry("stale-service", "default", StateTables.STARTED_SERVICES)
    record_service_repo("stale-service", tmp_path / "removed")
    active_services = get_active_service_names(clean_stale_entries=True)
    assert active_services == {"unresolved-service"}
    assert state.get_service_entries(StateTables.STARTED_SERVICES) == [
        "unresolved-service"
    ]


def _shared_dependency_config(service_name: str) -> dict[str, object]:
    return {
        "x-sentry-service-config": {
            "version": 0.1,
            "service_name": service_name,
            "dependencies": {
                "dependency-1": {
                    "description": "dependency-1",
                    "remote": {
                        "repo_name": "dependency-1",
                        "branch": "main",
                        "repo_link": "file://path/to/dependency-1",
                    },
                },
            },
            "modes": {"default": ["dependency-1"]},
        },
    }


@pytest.mark.parametrize("devenv_coderoot", [True, False])
def test_get_non_shared_remote_dependencies_after_upgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, devenv_coderoot: bool
) -> None:
    """
    Two services that share a remote dependency were started before state recorded
    repositories. Stopping one keeps the dependency: the other service's repository is
    backfilled from devenv's coderoot, or it stays in state as unresolved.
    """
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    coderoot = tmp_path / "src"
    for service_name in ("service-1", "service-2"):
        create_config_file(
            coderoot / service_name, _shared_dependency_config(service_name)
        )
    if devenv_coderoot:
        write_devenv_config(home, str(coderoot))
    state_db_file = Path(constants.STATE_DB_FILE)
    write_pre_repo_state_db(
        state_db_file, started={"service-1": "default", "service-2": "default"}
    )
    os.chdir(coderoot / "service-1")
    shared_dependency = InstalledRemoteDependency(
        service_name="dependency-1",
        repo_path=str(tmp_path / "dependency-1"),
        mode="default",
    )
    with (
        mock.patch(
            "devservices.utils.dependencies.get_installed_remote_dependencies",
            return_value={shared_dependency},
        ),
    ):
        service_to_stop = find_matching_service()
        assert (
            get_non_shared_remote_dependencies(
                service_to_stop, {shared_dependency}, exclude_local=False
            )
            == set()
        )
        assert State().get_service_entries(StateTables.STARTED_SERVICES) == [
            "service-1",
            "service-2",
        ]


def _remote_dependency_config(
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


def _service_with_remote_dependency(
    service_name: str, remote_service_name: str
) -> Service:
    return Service(
        name=service_name,
        repo_path=f"/path/to/{service_name}",
        config=ServiceConfig(
            version=0.1,
            service_name=service_name,
            dependencies={
                remote_service_name: Dependency(
                    description=remote_service_name,
                    dependency_type=DependencyType.SERVICE,
                    remote=RemoteConfig(
                        repo_name=remote_service_name,
                        repo_link=f"https://github.com/getsentry/{remote_service_name}",
                        branch="main",
                    ),
                ),
            },
            modes={"default": [remote_service_name]},
        ),
    )


def _cache_remote_dependency_cycle() -> Service:
    """Cache service-b -> service-a -> service-b and return service-a, which depends on service-b."""
    cache_dir = (
        Path(constants.DEVSERVICES_DEPENDENCIES_CACHE_DIR) / DEPENDENCY_CONFIG_VERSION
    )
    create_config_file(
        cache_dir / "service-a", _remote_dependency_config("service-a", "service-b")
    )
    create_config_file(
        cache_dir / "service-b", _remote_dependency_config("service-b", "service-a")
    )
    return _service_with_remote_dependency("service-a", "service-b")


def test_add_edge_to_itself_raises_dependency_cycle_error() -> None:
    node = DependencyNode(name="service-a", dependency_type=DependencyType.SERVICE)

    with pytest.raises(DependencyCycleError) as exc_info:
        DependencyGraph().add_edge(node, node)

    assert exc_info.value.cycle == ["service-a", "service-a"]
    assert str(exc_info.value) == ("Dependency cycle detected: service-a -> service-a")


def test_topological_sort_reports_the_services_in_the_cycle() -> None:
    service_a = DependencyNode(name="service-a", dependency_type=DependencyType.SERVICE)
    service_b = DependencyNode(name="service-b", dependency_type=DependencyType.SERVICE)
    service_c = DependencyNode(name="service-c", dependency_type=DependencyType.SERVICE)
    redis = DependencyNode(name="redis", dependency_type=DependencyType.COMPOSE)
    dependency_graph = DependencyGraph()
    dependency_graph.add_edge(service_a, redis)
    dependency_graph.add_edge(service_a, service_b)
    dependency_graph.add_edge(service_b, service_c)
    dependency_graph.add_edge(service_c, service_a)

    with pytest.raises(DependencyCycleError) as exc_info:
        dependency_graph.topological_sort()

    assert exc_info.value.cycle == ["service-a", "service-b", "service-c", "service-a"]


def test_construct_dependency_graph_remote_cycle() -> None:
    service = _cache_remote_dependency_cycle()

    with pytest.raises(DependencyCycleError) as exc_info:
        construct_dependency_graph(service, ["default"])

    assert exc_info.value.cycle == ["service-a", "service-b", "service-a"]


def test_install_and_verify_dependencies_cached_remote_cycle() -> None:
    service = _cache_remote_dependency_cycle()

    with pytest.raises(DependencyCycleError) as exc_info:
        install_and_verify_dependencies(service)

    assert exc_info.value.cycle == ["service-b", "service-a", "service-b"]


def test_install_and_verify_dependencies_fetched_remote_cycle() -> None:
    service = _service_with_remote_dependency("service-a", "service-b")

    with (
        mock.patch(
            "devservices.utils.dependencies.urllib.request.urlopen",
            side_effect=_url_dispatch(
                {
                    "service-a": _make_zip_bytes(
                        _remote_dependency_config("service-a", "service-b")
                    ),
                    "service-b": _make_zip_bytes(
                        _remote_dependency_config("service-b", "service-a")
                    ),
                }
            ),
        ),
        pytest.raises(DependencyCycleError) as exc_info,
    ):
        install_and_verify_dependencies(service, DependencyUpdateMode.FORCE)

    assert exc_info.value.cycle == ["service-b", "service-a", "service-b"]
