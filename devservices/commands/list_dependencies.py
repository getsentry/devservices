from __future__ import annotations

from argparse import ArgumentParser
from argparse import Namespace
from argparse import _SubParsersAction
from typing import TextIO
from typing import TypedDict

from sentry_sdk import capture_exception

from devservices.constants import DependencyType
from devservices.exceptions import ConfigError
from devservices.exceptions import ConfigNotFoundError
from devservices.exceptions import ServiceNotFoundError
from devservices.utils.console import Console
from devservices.utils.json_output import add_json_argument
from devservices.utils.json_output import json_command
from devservices.utils.json_output import json_requested
from devservices.utils.json_output import write_json
from devservices.utils.services import find_matching_service


class DependencyListing(TypedDict):
    name: str
    type: DependencyType
    description: str


class DependencyList(TypedDict):
    service: str
    dependencies: list[DependencyListing]


def add_parser(subparsers: _SubParsersAction[ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "list-dependencies", help="List the dependencies of a service"
    )
    parser.add_argument(
        "service_name",
        help="Name of the service to list the dependencies of",
        nargs="?",
        default=None,
    )
    add_json_argument(parser)
    parser.set_defaults(func=list_dependencies)


@json_command
def list_dependencies(args: Namespace, stdout: TextIO) -> None:
    """List the dependencies of a service."""
    console = Console()
    service_name = args.service_name

    try:
        service = find_matching_service(
            service_name, config_path=getattr(args, "config", None)
        )
    except ConfigNotFoundError as e:
        capture_exception(e, level="info")
        console.failure(
            f"{str(e)}. Please specify a service (i.e. `devservices list-dependencies sentry`) or run the command from a directory with a devservices configuration."
        )
        exit(1)
    except ConfigError as e:
        capture_exception(e)
        console.failure(str(e))
        exit(1)
    except ServiceNotFoundError as e:
        console.failure(str(e))
        exit(1)

    dependencies = [
        DependencyListing(
            name=dependency_name,
            type=dependency.dependency_type,
            description=dependency.description,
        )
        for dependency_name, dependency in service.config.dependencies.items()
    ]

    if json_requested(args):
        write_json(
            stdout, DependencyList(service=service.name, dependencies=dependencies)
        )
        return

    if not dependencies:
        console.info(f"No dependencies found for {service.name}")
        return

    console.info(f"Dependencies of {service.name}:")
    for dependency in dependencies:
        console.info(f"- {dependency['name']}: {dependency['description']}")
