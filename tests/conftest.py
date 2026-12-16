from __future__ import annotations

import pytest

from devservices.utils.github import _get_token
from devservices.utils.state import State


@pytest.fixture(autouse=True)
def clear_singleton_instance() -> None:
    State._instance = None


@pytest.fixture(autouse=True)
def isolated_state_db(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep tests that do not set STATE_DB_FILE out of the developer's state database."""
    state_db_file = tmp_path_factory.mktemp("state") / "state"
    monkeypatch.setattr("devservices.utils.state.STATE_DB_FILE", str(state_db_file))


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
