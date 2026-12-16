from __future__ import annotations

from argparse import ArgumentParser
from argparse import Namespace
from argparse import _SubParsersAction
from typing import TextIO
from typing import TypedDict

from sentry_sdk import capture_exception

from devservices.exceptions import ConfigError
from devservices.utils.console import Console
from devservices.utils.json_output import add_json_argument
from devservices.utils.json_output import json_command
from devservices.utils.json_output import json_requested
from devservices.utils.json_output import write_json
from devservices.utils.services import get_known_services
from devservices.utils.services import unresolved_service_message
from devservices.utils.state import ServiceState
from devservices.utils.state import State
from devservices.utils.state import StateTables


class ServiceListing(TypedDict):
    name: str
    status: ServiceState
    modes: list[str]
    repo_path: str | None


class ServiceList(TypedDict):
    services: list[ServiceListing]


def add_parser(subparsers: _SubParsersAction[ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "list-services", help="List the services that devservices knows", aliases=["ls"]
    )
    parser.add_argument(
        "-a",
        "--all",
        action="store_true",
        help="Show all services, including stopped ones",
    )
    add_json_argument(parser)
    parser.set_defaults(func=list_services)


@json_command
def list_services(args: Namespace, stdout: TextIO) -> None:
    """List the services that devservices has started or toggled, and the current directory's."""
    console = Console()
    output_json = json_requested(args)
    try:
        services = get_known_services()
    except ConfigError as e:
        capture_exception(e)
        console.failure(str(e))
        if output_json:
            exit(1)
        return
    state = State()
    starting_services = set(state.get_service_entries(StateTables.STARTING_SERVICES))
    started_services = set(state.get_service_entries(StateTables.STARTED_SERVICES))
    running_services = starting_services.union(started_services)
    unresolved_services = sorted(
        running_services.difference(service.name for service in services)
    )

    def service_state(service_name: str) -> ServiceState:
        if service_name in starting_services:
            return ServiceState.STARTING
        if service_name in started_services:
            return ServiceState.STARTED
        return ServiceState.STOPPED

    def active_modes(service_name: str) -> list[str]:
        return state.get_active_modes_for_service(
            service_name, StateTables.STARTING_SERVICES
        ) or state.get_active_modes_for_service(
            service_name, StateTables.STARTED_SERVICES
        )

    services_to_show = (
        services if args.all else [s for s in services if s.name in running_services]
    )

    if output_json:
        for service_name in unresolved_services:
            console.warning(unresolved_service_message(service_name))
        listings = [
            ServiceListing(
                name=service.name,
                status=service_state(service.name),
                modes=active_modes(service.name),
                repo_path=service.repo_path,
            )
            for service in services_to_show
        ] + [
            ServiceListing(
                name=service_name,
                status=service_state(service_name),
                modes=active_modes(service_name),
                repo_path=None,
            )
            for service_name in unresolved_services
        ]
        write_json(stdout, ServiceList(services=listings))
        return

    if not services and not unresolved_services:
        console.warning(
            "No services found. devservices lists the services it has started or "
            "toggled, and the service in the current directory."
        )
        return

    if args.all:
        console.info("Known services:")
    else:
        console.info("Running services:")

    for service in services_to_show:
        console.info(f"- {service.name}")
        console.info(f"  modes: {active_modes(service.name)}")
        console.info(f"  status: {service_state(service.name)}")
        console.info(f"  location: {service.repo_path}")

    for service_name in unresolved_services:
        console.info(f"- {service_name}")
        console.info("  status: running")
        console.info("  location: unknown")
        console.warning(f"  {unresolved_service_message(service_name)}")

    if not args.all:
        stopped_count = len(services) - len(services_to_show)
        if stopped_count > 0:
            console.info(
                f"\n{stopped_count} stopped service(s) not shown. Use --all/-a to see them."
            )
