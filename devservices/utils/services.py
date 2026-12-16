from __future__ import annotations

import os
from dataclasses import dataclass

from sentry_sdk import logger as sentry_logger

from devservices.configs.service_config import ServiceConfig
from devservices.configs.service_config import default_config_path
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
    # The config file it was loaded from, or None for the repository's default.
    config_path: str | None = None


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

    service = find_service_by_name(service_name)
    if service is None:
        raise ServiceNotFoundError(
            f"Service '{service_name}' not found. devservices finds a service by "
            "name in the current directory, or in the repository it was last "
            f"started or toggled from. Run the command from {service_name}'s "
            "repository."
        )
    return service


def find_service_by_name(service_name: str) -> Service | None:
    """Find a service in the current directory, then where state recorded it."""
    # The current directory wins over the recorded repository, so a command run
    # in another checkout of the same service acts on that checkout.
    try:
        service = _load_named_service(os.getcwd(), None, service_name)
    except (ConfigParseError, ConfigValidationError):
        # An invalid config in the current directory may belong to another
        # service, so it fails the lookup only when the record does not resolve.
        recorded_service = _load_recorded_service(service_name)
        if recorded_service is None:
            Console().warning(f"{os.getcwd()} was found with an invalid config")
            raise
        return recorded_service
    return service or _load_recorded_service(service_name)


def record_service(service: Service) -> None:
    """Record the repository and config file of a service, so commands can name it from anywhere."""
    State().update_service_repo(
        service.name,
        service.repo_path,
        service.config_path or default_config_path(service.repo_path),
    )


def unresolved_service_message(service_name: str) -> str:
    """Explain an active service whose repository devservices does not know."""
    return (
        f"{service_name} is running, but devservices does not know its repository. "
        f"Run `devservices up` in {service_name}'s repository to record it."
    )


def get_known_services() -> list[Service]:
    """Return the services that state records a repository for, and the current directory's service."""
    services: dict[str, Service] = {}
    try:
        cwd_service = _load_service(os.getcwd(), None)
        services[cwd_service.name] = cwd_service
    except ConfigNotFoundError:
        pass
    for service_name in State().get_service_repos():
        if service_name in services:
            continue
        service = find_service_by_name(service_name)
        if service is not None:
            services[service.name] = service
    return sorted(services.values(), key=lambda service: service.name)


def get_active_service_names(clean_stale_entries: bool = False) -> set[str]:
    """Get the names of all services currently starting or started.

    Args:
        clean_stale_entries: If True, remove stale entries from the state
            database and exclude them from the result. A service is stale when
            its recorded repository no longer has its config. A service with no
            recorded repository is kept: it may still be running, and other
            services may share its dependencies.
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
        if (
            state.get_service_repo(service_name) is None
            or find_service_by_name(service_name) is not None
        ):
            valid_services.add(service_name)
            continue
        sentry_logger.warning(
            "Stale service entry found in state database, removing",
            extra={"service_name": service_name},
        )
        console.warning(
            f"Removed {service_name} from devservices state: its recorded "
            "repository no longer has its config. If its containers still run, "
            "run `devservices purge`."
        )
        state.remove_stale_service_entry(service_name)
    return valid_services


def _load_recorded_service(service_name: str) -> Service | None:
    service_repo = State().get_service_repo(service_name)
    if service_repo is None:
        return None
    try:
        return _load_named_service(
            service_repo.repo_path, service_repo.config_path, service_name
        )
    except (ConfigParseError, ConfigValidationError):
        Console().warning(f"{service_repo.repo_path} was found with an invalid config")
        raise


def _load_named_service(
    repo_path: str, config_path: str | None, service_name: str
) -> Service | None:
    try:
        service = _load_service(repo_path, config_path)
    except ConfigNotFoundError:
        return None
    return service if service.name.lower() == service_name.lower() else None


def _load_service(repo_path: str, config_path: str | None) -> Service:
    service_config = load_service_config_from_file(repo_path, config_path=config_path)
    return Service(
        name=service_config.service_name,
        repo_path=repo_path,
        config=service_config,
        config_path=config_path,
    )
