from __future__ import annotations

import os
import sys
from collections.abc import Iterator

import pytest

from devservices import constants
from devservices.utils.github import _get_token
from devservices.utils.state import State

# devservices.main initializes the Sentry SDK when it is imported.
os.environ["DEVSERVICES_DISABLE_SENTRY"] = "1"

# The real directories that devservices writes to. Each test gets its own copy of
# them, and the audit hook below blocks writes under the real ones.
USER_DIRS = {
    "cache": constants.DEVSERVICES_CACHE_DIR.rstrip(os.sep),
    "local": constants.DEVSERVICES_LOCAL_DIR.rstrip(os.sep),
    "docker-cli-plugins": constants.DOCKER_USER_PLUGIN_DIR.rstrip(os.sep),
}
USER_PATH_CONSTANTS = (
    "DEVSERVICES_CACHE_DIR",
    "DEVSERVICES_DEPENDENCIES_CACHE_DIR",
    "DEVSERVICES_LATEST_VERSION_CACHE_FILE",
    "DEVSERVICES_LOCAL_DIR",
    "DEVSERVICES_SUPERVISOR_CONFIG_DIR",
    "DOCKER_USER_PLUGIN_DIR",
    "STATE_DB_FILE",
)
WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
# Audit events that change the file system, and the indexes of their path arguments.
WRITE_EVENTS = {
    "os.mkdir": (0,),
    "os.remove": (0,),
    "os.rename": (0, 1),
    "os.replace": (0, 1),
    "os.rmdir": (0,),
    "os.symlink": (1,),
    "os.truncate": (0,),
    "shutil.copyfile": (1,),
    "shutil.rmtree": (0,),
    "sqlite3.connect": (0,),
}
real_dir_writes: list[str] = []


def _split_user_path(path: str) -> tuple[str, str] | None:
    """Return the USER_DIRS label of an absolute path and the rest of the path under it."""
    for label, root in USER_DIRS.items():
        if path == root or path.startswith(root + os.sep):
            return label, path[len(root) :]
    return None


def _block_user_dir_writes(event: str, args: tuple[object, ...]) -> None:
    if event == "open":
        path, mode, flags = args
        writes = (isinstance(mode, str) and any(c in mode for c in "wax+")) or (
            isinstance(flags, int) and flags & WRITE_FLAGS
        )
        paths = [path] if writes else []
    elif event in WRITE_EVENTS:
        paths = [args[i] for i in WRITE_EVENTS[event]]
    else:
        return
    for path in paths:
        if isinstance(path, os.PathLike):
            path = path.__fspath__()
        if not isinstance(path, (str, bytes)):
            continue
        absolute = os.path.abspath(os.fsdecode(path))
        if _split_user_path(absolute) is not None:
            real_dir_writes.append(f"{event} {absolute}")
            raise PermissionError(f"test wrote under a real user directory: {absolute}")


sys.addaudithook(_block_user_dir_writes)


@pytest.fixture(autouse=True)
def restore_working_directory(monkeypatch: pytest.MonkeyPatch) -> None:
    """Restore the working directory after each test, because many tests os.chdir into tmp_path."""
    monkeypatch.chdir(os.getcwd())


@pytest.fixture(autouse=True)
def clear_singleton_instance() -> None:
    State._instance = None


@pytest.fixture(autouse=True)
def isolated_user_dirs(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """Point every module's copy of the user directory constants at a per-test directory.

    Fails the test if anything still wrote under the real directories.
    """
    home = tmp_path_factory.mktemp("home")
    replacements = {}
    for name in USER_PATH_CONSTANTS:
        real = getattr(constants, name)
        split = _split_user_path(real)
        assert split is not None, f"{name} is not under USER_DIRS"
        label, rest = split
        replacements[name] = (real, str(home / label) + rest)
    for module_name, module in list(sys.modules.items()):
        if module_name != "devservices" and not module_name.startswith("devservices."):
            continue
        for name, (real, replacement) in replacements.items():
            if getattr(module, name, None) == real:
                monkeypatch.setattr(module, name, replacement)
    real_dir_writes.clear()
    yield
    if real_dir_writes:
        pytest.fail("Wrote under real user directories:\n" + "\n".join(real_dir_writes))


@pytest.fixture(autouse=True)
def deterministic_github_auth(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep GitHub token resolution deterministic and offline.

    Without this, any test that fetches a dependency would consult the ambient
    GITHUB_TOKEN/GH_TOKEN env vars and shell out to the real `gh` CLI, which is
    slow and varies between local and CI environments. Tests that exercise the
    auth logic itself override these patches.

    Integration tests opt out so they can authenticate against real GitHub.
    """
    _get_token.cache_clear()
    if request.node.get_closest_marker("integration"):
        return
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.setattr(
        "devservices.utils.github.shutil.which", lambda *_args, **_kwargs: None
    )
    # Treat the warning as already emitted so unauthenticated fetches stay quiet.
    monkeypatch.setattr("devservices.utils.github._auth_warned", True)
