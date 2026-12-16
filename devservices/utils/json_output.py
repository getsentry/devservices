from __future__ import annotations

import functools
import json
import sys
from argparse import ArgumentParser
from argparse import Namespace
from collections.abc import Callable
from collections.abc import Iterator
from collections.abc import Mapping
from contextlib import contextmanager
from contextlib import redirect_stdout
from typing import TextIO


def add_json_argument(parser: ArgumentParser) -> None:
    parser.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="Print one JSON document to stdout. Messages and errors go to stderr.",
    )


def json_requested(args: Namespace) -> bool:
    return bool(getattr(args, "json", False))


@contextmanager
def json_mode(enabled: bool) -> Iterator[TextIO]:
    """Yield the stream for the JSON document.

    When enabled, everything else written to stdout goes to stderr, so stdout
    carries only the JSON document.
    """
    stdout = sys.stdout
    if not enabled:
        yield stdout
        return
    with redirect_stdout(sys.stderr):
        yield stdout


def json_command(
    command: Callable[[Namespace, TextIO], None],
) -> Callable[[Namespace], None]:
    """Run command in JSON mode when args.json is set, and pass it the stream for the JSON document."""

    @functools.wraps(command)
    def run(args: Namespace) -> None:
        with json_mode(json_requested(args)) as stdout:
            command(args, stdout)

    return run


def write_json(stream: TextIO, document: Mapping[str, object]) -> None:
    json.dump(document, stream, indent=2)
    stream.write("\n")
    stream.flush()
