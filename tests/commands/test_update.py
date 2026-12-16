from __future__ import annotations

from argparse import Namespace
from unittest import mock

import pytest

from devservices.commands.update import update
from devservices.exceptions import DevservicesUpdateError


@mock.patch("devservices.commands.update.metadata.version", return_value="0.0.1")
@mock.patch("devservices.commands.update.check_for_update", return_value="1.0.0")
def test_update_prints_upgrade_commands(
    mock_check_for_update: mock.Mock,
    mock_metadata_version: mock.Mock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    update(Namespace())
    captured = capsys.readouterr()
    assert "A new version of devservices is available: 1.0.0" in captured.out
    assert "uv tool upgrade devservices" in captured.out
    assert "set devservices>=1.0.0 in pyproject.toml" in captured.out
    assert "uv lock --upgrade-package devservices && uv sync" in captured.out


@mock.patch("devservices.commands.update.metadata.version", return_value="0.0.1")
@mock.patch("devservices.commands.update.check_for_update", return_value=None)
def test_update_check_for_update_error(
    mock_check_for_update: mock.Mock,
    mock_metadata_version: mock.Mock,
) -> None:
    with pytest.raises(DevservicesUpdateError, match="Failed to check for updates."):
        update(Namespace())


@mock.patch("devservices.commands.update.metadata.version", return_value="1.0.0")
@mock.patch("devservices.commands.update.check_for_update", return_value="1.0.0")
def test_update_already_on_latest_version(
    mock_check_for_update: mock.Mock,
    mock_metadata_version: mock.Mock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    update(Namespace())
    captured = capsys.readouterr()
    assert "You're already on the latest version." in captured.out
