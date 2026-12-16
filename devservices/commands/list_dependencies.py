from __future__ import annotations

from argparse import ArgumentParser
from argparse import Namespace
from argparse import _SubParsersAction
from typing import TextIO
from typing import TypedDict

from sentry_sdk import capture_exception

from devservices.configs.service_config import ServiceConfig
from devservices.constants import DependencyType
from devservices.exceptions import ConfigError
from devservices.exceptions import ConfigNotFoundError
from devservices.exceptions import DependencyError
from devservices.exceptions import ModeDoesNotExistError
from devservices.exceptions import ServiceNotFoundError
from devservices.utils.console import Console
from devservices.utils.dependencies import get_remote_dependency_config
from devservices.utils.dependencies import install_dependencies
from devservices.utils.dependencies import raise_if_dependency_cycle
from devservices.utils.dependencies import verify_local_dependencies
from devservices.utils.dependencies import verify_local_dependency
from devservices.utils.json_output import add_json_argument
from devservices.utils.json_output import json_command
from devservices.utils.json_output import json_requested
from devservices.utils.json_output import write_json
from devservices.utils.services import find_matching_service


class DependencyListing(TypedDict):
    name: str
    type: DependencyType
    description: str
    dependencies: list[DependencyListing] | None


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
    parser.add_argument(
        "--offline",
        help="Use cached remote dependency configs without accessing the network",
        action="store_true",
        default=False,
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

    offline = getattr(args, "offline", False)
    try:
        remote_dependencies = list(service.config.dependencies.values())
        if not offline and not verify_local_dependencies(remote_dependencies):
            install_dependencies(remote_dependencies)
        dependencies = _list_dependency_tree(
            service.config,
            list(service.config.dependencies),
            ancestors=(),
            offline=offline,
        )
    except DependencyError as de:
        capture_exception(de)
        console.failure(
            f"{str(de)}. If this error persists, try running `devservices purge`"
        )
        exit(1)
    except (ConfigError, ModeDoesNotExistError) as e:
        capture_exception(e)
        console.failure(str(e))
        exit(1)

    if json_requested(args):
        write_json(
            stdout, DependencyList(service=service.name, dependencies=dependencies)
        )
        return

    if not dependencies:
        console.info(f"No dependencies found for {service.name}")
        return

    console.info(f"Dependencies of {service.name}:")
    _print_dependency_tree(console, dependencies, indentation="")


def _list_dependency_tree(
    service_config: ServiceConfig,
    dependency_names: list[str],
    ancestors: tuple[str, ...],
    offline: bool,
) -> list[DependencyListing]:
    """List the named dependencies of service_config in config order.

    Each remote dependency lists the dependencies of its mode. Its config must
    already be cached, except with offline, where an uncached remote
    dependency lists None.
    """
    raise_if_dependency_cycle(ancestors, service_config.service_name)
    ancestors = (*ancestors, service_config.service_name)
    listings: list[DependencyListing] = []
    for dependency_name, dependency in service_config.dependencies.items():
        if dependency_name not in dependency_names:
            continue
        nested_listings: list[DependencyListing] | None = []
        if (
            dependency.remote is not None
            and offline
            and not verify_local_dependency(dependency.remote)
        ):
            nested_listings = None
        elif dependency.remote is not None:
            remote_config = get_remote_dependency_config(dependency.remote)
            if dependency.remote.mode not in remote_config.modes:
                raise ModeDoesNotExistError(
                    service_name=remote_config.service_name,
                    mode=dependency.remote.mode,
                    available_modes=list(remote_config.modes),
                )
            nested_listings = _list_dependency_tree(
                remote_config,
                remote_config.modes[dependency.remote.mode],
                ancestors,
                offline,
            )
        listings.append(
            DependencyListing(
                name=dependency_name,
                type=dependency.dependency_type,
                description=dependency.description,
                dependencies=nested_listings,
            )
        )
    return listings


def _print_dependency_tree(
    console: Console, dependencies: list[DependencyListing], indentation: str
) -> None:
    for dependency in dependencies:
        line = f"{indentation}- {dependency['name']}: {dependency['description']}"
        if dependency["dependencies"] is None:
            console.info(f"{line} (dependencies unknown: config not cached)")
            continue
        console.info(line)
        _print_dependency_tree(console, dependency["dependencies"], indentation + "  ")
