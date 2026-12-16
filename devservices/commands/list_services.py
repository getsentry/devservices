from __future__ import annotations

from argparse import ArgumentParser
from argparse import Namespace
from argparse import _SubParsersAction

from sentry_sdk import capture_exception

from devservices.exceptions import ConfigError
from devservices.utils.console import Console
from devservices.utils.services import get_known_services
from devservices.utils.services import unresolved_service_message
from devservices.utils.state import State
from devservices.utils.state import StateTables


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
    parser.set_defaults(func=list_services)


def list_services(args: Namespace) -> None:
    """List the services that devservices has started or toggled, and the current directory's."""
    console = Console()
    try:
        services = get_known_services()
    except ConfigError as e:
        capture_exception(e)
        console.failure(str(e))
        return
    state = State()
    starting_services = set(state.get_service_entries(StateTables.STARTING_SERVICES))
    started_services = set(state.get_service_entries(StateTables.STARTED_SERVICES))
    running_services = starting_services.union(started_services)
    unresolved_services = sorted(
        running_services.difference(service.name for service in services)
    )

    if not services and not unresolved_services:
        console.warning(
            "No services found. devservices lists the services it has started or "
            "toggled, and the service in the current directory."
        )
        return

    services_to_show = (
        services if args.all else [s for s in services if s.name in running_services]
    )

    if args.all:
        console.info("Known services:")
    else:
        console.info("Running services:")

    for service in services_to_show:
        status = "stopped"
        if service.name in starting_services:
            status = "starting"
        elif service.name in started_services:
            status = "started"
        active_starting_modes = state.get_active_modes_for_service(
            service.name, StateTables.STARTING_SERVICES
        )
        active_started_modes = state.get_active_modes_for_service(
            service.name, StateTables.STARTED_SERVICES
        )
        active_modes = active_starting_modes or active_started_modes
        console.info(f"- {service.name}")
        console.info(f"  modes: {active_modes}")
        console.info(f"  status: {status}")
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
