from __future__ import annotations

import os
from dataclasses import dataclass

from sentry_sdk import logger as sentry_logger

from devservices.configs.service_config import ServiceConfig
from devservices.configs.service_config import load_service_config_from_file
from devservices.exceptions import ConfigNotFoundError
from devservices.exceptions import ConfigParseError
from devservices.exceptions import ConfigValidationError
from devservices.exceptions import ServiceNotFoundError
from devservices.utils.console import Console
from devservices.utils.state import State
from devservices.utils.state import StateTables


@dataclass
class Service:
    name: str
    repo_path: str
    config: ServiceConfig


def find_matching_service(
    service_name: str | None = None, config_path: str | None = None
) -> Service:
    """Find a service by name, or the service of the current directory or of config_path."""
    if config_path is not None and service_name is not None:
        raise ConfigValidationError(
            "Cannot specify both a service name and a custom config path"
        )
    if service_name is None:
        if config_path is not None:
            config_path = os.path.abspath(config_path)
        return _load_service(os.getcwd(), config_path)

    service = _find_service_by_name(service_name)
    if service is None:
        raise ServiceNotFoundError(
            f"Service '{service_name}' not found. devservices finds a service by "
            "name in the current directory, or in the repository it was last "
            f"started or toggled from. Run the command from {service_name}'s "
            "repository."
        )
    return service


def get_known_services() -> list[Service]:
    """Return the services that state records a repository for, and the current directory's service."""
    services: dict[str, Service] = {}
    try:
        cwd_service = _load_service(os.getcwd(), None)
        services[cwd_service.name] = cwd_service
    except ConfigNotFoundError:
        pass
    for service_name in State().get_service_repo_paths():
        if service_name in services:
            continue
        service = _find_service_by_name(service_name)
        if service is not None:
            services[service.name] = service
    return sorted(services.values(), key=lambda service: service.name)


def get_active_service_names(clean_stale_entries: bool = False) -> set[str]:
    """Get the names of all services currently starting or started.

    Args:
        clean_stale_entries: If True, verify that each service still resolves to
            a repository. Stale entries, whose recorded repository no longer has
            the service's config, are removed from the state database and
            excluded from the result.
    """
    state = State()
    starting_services = set(state.get_service_entries(StateTables.STARTING_SERVICES))
    started_services = set(state.get_service_entries(StateTables.STARTED_SERVICES))
    active_services = starting_services.union(started_services)

    if not clean_stale_entries:
        return active_services

    console = Console()
    valid_services: set[str] = set()
    for service_name in active_services:
        if _find_service_by_name(service_name) is not None:
            valid_services.add(service_name)
            continue
        sentry_logger.warning(
            "Stale service entry found in state database, removing",
            extra={"service_name": service_name},
        )
        console.warning(
            f"Removed {service_name} from devservices state: its repository is "
            "unknown or no longer has its config. If its containers still run, "
            f"run `devservices up` and then `devservices down` in {service_name}'s "
            "repository, or run `devservices purge`."
        )
        state.remove_stale_service_entry(service_name)
    return valid_services


def _find_service_by_name(service_name: str) -> Service | None:
    # The current directory wins over the recorded repository, so a command run
    # in another checkout of the same service acts on that checkout.
    for repo_path in (os.getcwd(), State().get_service_repo_path(service_name)):
        if repo_path is None:
            continue
        try:
            service = _load_service(repo_path, None)
        except ConfigNotFoundError:
            continue
        except (ConfigParseError, ConfigValidationError):
            Console().warning(f"{repo_path} was found with an invalid config")
            raise
        if service.name.lower() == service_name.lower():
            return service
    return None


def _load_service(repo_path: str, config_path: str | None) -> Service:
    service_config = load_service_config_from_file(repo_path, config_path=config_path)
    return Service(
        name=service_config.service_name,
        repo_path=repo_path,
        config=service_config,
    )
