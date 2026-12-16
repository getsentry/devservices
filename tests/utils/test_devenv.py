from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from unittest import mock

import pytest

from devservices.utils.devenv import get_coderoot


@pytest.fixture
def home(tmp_path: Path) -> Iterator[Path]:
    with mock.patch("devservices.utils.devenv.home", str(tmp_path)):
        yield tmp_path


def test_get_coderoot_from_devenv_config(home: Path) -> None:
    config = home / ".config" / "sentry-devenv" / "config.ini"
    config.parent.mkdir(parents=True)
    config.write_text("[devenv]\ncoderoot = /src\n")
    assert get_coderoot() == "/src"


def test_get_coderoot_defaults_to_home_code_without_devenv_config(home: Path) -> None:
    assert get_coderoot() == str(home / "code")


def test_get_coderoot_defaults_to_home_code_without_coderoot(home: Path) -> None:
    config = home / ".config" / "sentry-devenv" / "config.ini"
    config.parent.mkdir(parents=True)
    config.write_text("[devenv]\n")
    assert get_coderoot() == str(home / "code")
