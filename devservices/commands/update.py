from __future__ import annotations

from argparse import ArgumentParser
from argparse import Namespace
from argparse import _SubParsersAction
from importlib import metadata

from devservices.exceptions import DevservicesUpdateError
from devservices.utils.check_for_update import check_for_update
from devservices.utils.console import Console


def add_parser(subparsers: _SubParsersAction[ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "update", help="Check for a newer devservices and print how to upgrade"
    )
    parser.set_defaults(func=update)


def update(_args: Namespace) -> None:
    console = Console()
    current_version = metadata.version("devservices")
    latest_version = check_for_update()

    if latest_version is None:
        raise DevservicesUpdateError("Failed to check for updates.")

    if latest_version == current_version:
        console.warning("You're already on the latest version.")
        return

    console.warning(f"A new version of devservices is available: {latest_version}")
    console.warning("If devservices is a global tool, run: uv tool upgrade devservices")
    console.warning(
        f"If your repository pins it, set devservices>={latest_version} in pyproject.toml, "
        "then run: uv lock --upgrade-package devservices && uv sync"
    )
