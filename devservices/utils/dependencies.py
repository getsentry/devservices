from __future__ import annotations

import io
import os
import shutil
import urllib.error
import urllib.request
import zipfile
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import as_completed
from dataclasses import dataclass
from enum import StrEnum
from typing import TypeGuard

from sentry_sdk import logger as sentry_logger

from devservices.configs.service_config import Dependency
from devservices.configs.service_config import RemoteConfig
from devservices.configs.service_config import ServiceConfig
from devservices.configs.service_config import load_service_config_from_file
from devservices.constants import CONFIG_FILE_NAME
from devservices.constants import DEPENDENCY_CONFIG_VERSION
from devservices.constants import DEVSERVICES_DEPENDENCIES_CACHE_DIR
from devservices.constants import DEVSERVICES_DIR_NAME
from devservices.constants import DOWNLOAD_TIMEOUT
from devservices.constants import DependencyType
from devservices.exceptions import ConfigNotFoundError
from devservices.exceptions import ConfigParseError
from devservices.exceptions import ConfigValidationError
from devservices.exceptions import DependencyCycleError
from devservices.exceptions import DependencyError
from devservices.exceptions import DependencyNotInstalledError
from devservices.exceptions import GitHubTokenRejectedError
from devservices.exceptions import InvalidDependencyConfigError
from devservices.exceptions import ModeDoesNotExistError
from devservices.utils import github
from devservices.utils.console import Console
from devservices.utils.file_lock import lock
from devservices.utils.retry import retry
from devservices.utils.services import Service
from devservices.utils.services import find_service_by_name
from devservices.utils.services import get_active_service_names
from devservices.utils.services import unresolved_service_message
from devservices.utils.state import ServiceRuntime
from devservices.utils.state import State
from devservices.utils.state import StateTables


@dataclass(frozen=True, eq=True)
class DependencyNode:
    name: str
    dependency_type: DependencyType

    def __str__(self) -> str:
        return self.name


class DependencyGraph:
    def __init__(self) -> None:
        self.graph: dict[DependencyNode, set[DependencyNode]] = dict()

    def add_node(self, node: DependencyNode) -> None:
        if node not in self.graph:
            self.graph[node] = set()

    def add_edge(self, from_node: DependencyNode, to_node: DependencyNode) -> None:
        if from_node == to_node:
            raise DependencyCycleError([from_node.name, to_node.name])
        if from_node not in self.graph:
            self.add_node(from_node)
        if to_node not in self.graph:
            self.add_node(to_node)

        self.graph[from_node].add(to_node)

    def topological_sort(self) -> list[DependencyNode]:
        in_degree = {service_name: 0 for service_name in self.graph}

        for service_node in self.graph.keys():
            for dependency_node in self.graph[service_node]:
                in_degree[dependency_node] += 1

        queue = deque(
            [
                dependency_node
                for dependency_node in self.graph
                if in_degree[dependency_node] == 0
            ]
        )
        topological_order = list()

        while queue:
            service_node = queue.popleft()
            topological_order.append(service_node)

            for dependency_node in self.graph[service_node]:
                in_degree[dependency_node] -= 1
                if in_degree[dependency_node] == 0:
                    queue.append(dependency_node)

        if len(topological_order) != len(self.graph):
            raise DependencyCycleError([node.name for node in self._find_cycle()])

        return topological_order

    def _find_cycle(self) -> list[DependencyNode]:
        """Return the nodes of one cycle, with the first node repeated at the end."""
        finished: set[DependencyNode] = set()
        path: list[DependencyNode] = []

        def visit(node: DependencyNode) -> list[DependencyNode] | None:
            if node in path:
                return [*path[path.index(node) :], node]
            if node in finished:
                return None
            path.append(node)
            for dependency_node in sorted(self.graph[node], key=_node_sort_key):
                cycle = visit(dependency_node)
                if cycle is not None:
                    return cycle
            path.pop()
            finished.add(node)
            return None

        for node in sorted(self.graph, key=_node_sort_key):
            cycle = visit(node)
            if cycle is not None:
                return cycle
        raise AssertionError("topological_sort found a cycle that _find_cycle did not")

    def get_starting_order(self) -> list[DependencyNode]:
        return list(reversed(self.topological_sort()))


def _node_sort_key(node: DependencyNode) -> tuple[str, str]:
    return (node.name, node.dependency_type.value)


def raise_if_dependency_cycle(ancestors: tuple[str, ...], service_name: str) -> None:
    """Raise DependencyCycleError if service_name already depends on itself through ancestors."""
    if service_name in ancestors:
        raise DependencyCycleError(
            [*ancestors[ancestors.index(service_name) :], service_name]
        )


@dataclass(frozen=True)
class InstalledRemoteDependency:
    service_name: str
    repo_path: str
    mode: str = "default"


class DependencyUpdateMode(StrEnum):
    """Controls how remote dependencies are resolved during installation.

    FORCE always fetches from the network, IF_NEEDED uses the cache when valid and
    otherwise fetches, and OFFLINE never fetches and raises if the cache is
    incomplete.
    """

    FORCE = "force"
    IF_NEEDED = "if_needed"
    OFFLINE = "offline"


def install_and_verify_dependencies(
    service: Service,
    update_mode: DependencyUpdateMode = DependencyUpdateMode.IF_NEEDED,
    modes: list[str] | None = None,
) -> set[InstalledRemoteDependency]:
    """
    Install and verify dependencies for a service.

    update_mode controls whether dependencies are fetched from the network. See
    DependencyUpdateMode.
    """
    if modes is None:
        modes = ["default"]
    mode_dependencies = set()
    for mode in modes:
        if mode not in service.config.modes:
            raise ModeDoesNotExistError(
                service_name=service.name,
                mode=mode,
                available_modes=list(service.config.modes.keys()),
            )
        mode_dependencies.update(service.config.modes[mode])
    matching_dependencies = [
        dependency
        for dependency_key, dependency in list(service.config.dependencies.items())
        if dependency_key in mode_dependencies
    ]

    skip_dependency_install = update_mode is DependencyUpdateMode.OFFLINE or (
        update_mode is DependencyUpdateMode.IF_NEEDED
        and verify_local_dependencies(matching_dependencies)
    )

    if skip_dependency_install:
        remote_dependencies = get_installed_remote_dependencies(matching_dependencies)
    else:
        # TODO: Figure out how to handle this case as installing dependencies may not be the right thing to do
        #       since the dependencies may have changed since the service was started.
        remote_dependencies = install_dependencies(matching_dependencies)

    return remote_dependencies


def verify_local_dependency(remote_config: RemoteConfig) -> bool:
    local_dependency_path = os.path.join(
        DEVSERVICES_DEPENDENCIES_CACHE_DIR,
        DEPENDENCY_CONFIG_VERSION,
        remote_config.repo_name,
        DEVSERVICES_DIR_NAME,
        CONFIG_FILE_NAME,
    )
    return os.path.exists(local_dependency_path)


def verify_local_dependencies(dependencies: list[Dependency]) -> bool:
    remote_configs = _get_remote_configs(dependencies)

    # Short circuit to avoid doing unnecessary work
    if len(remote_configs) == 0:
        return True

    if not os.path.exists(DEVSERVICES_DEPENDENCIES_CACHE_DIR):
        return False

    return all(
        verify_local_dependency(remote_config) for remote_config in remote_configs
    )


def get_non_shared_remote_dependencies(
    service_to_stop: Service,
    remote_dependencies: set[InstalledRemoteDependency],
    exclude_local: bool,
) -> set[InstalledRemoteDependency]:
    state = State()
    active_services = get_active_service_names(clean_stale_entries=True)
    # We don't care about the remote dependencies of the service we are stopping
    active_services.discard(service_to_stop.name)

    active_modes: dict[str, list[str]] = dict()
    for active_service in active_services:
        # TODO: We probably shouldn't use an OR here, but an AND
        starting_modes = state.get_active_modes_for_service(
            active_service, StateTables.STARTING_SERVICES
        )
        started_modes = state.get_active_modes_for_service(
            active_service, StateTables.STARTED_SERVICES
        )
        active_modes[active_service] = starting_modes or started_modes

    other_running_remote_dependencies: set[InstalledRemoteDependency] = set()
    base_running_service_names: set[str] = set()
    for started_service_name in active_services:
        started_service = find_service_by_name(started_service_name)
        if started_service is None:
            # Its dependencies are unknown, so keep every remote dependency.
            Console().warning(
                f"{unresolved_service_message(started_service_name)} "
                "Leaving remote dependencies running in case it uses them."
            )
            return set()
        started_service_runtime = state.get_service_runtime(started_service_name)
        if exclude_local or started_service_runtime != ServiceRuntime.LOCAL:
            # TODO: In theory, we should only be able to run the base-service when a dependent service is running if
            # 1. the dependent service is using a mode that doesn't include the base-service
            # 2. the base-service is using a local runtime
            # But we don't restrict the other cases currently
            for dependency_name in service_to_stop.config.dependencies.keys():
                if dependency_name == started_service.config.service_name:
                    base_running_service_names.add(started_service_name)

        started_service_modes = active_modes[started_service_name]
        # Only consider the dependencies of the modes that are running
        started_service_dependencies: dict[str, Dependency] = dict()
        for started_service_mode in started_service_modes:
            for dependency_name in started_service.config.modes[started_service_mode]:
                started_service_dependencies[dependency_name] = (
                    started_service.config.dependencies[dependency_name]
                )

        installed_remote_dependencies = get_installed_remote_dependencies(
            list(started_service_dependencies.values())
        )
        # TODO: There is an edge case here where there is a shared remote dependency with different modes
        other_running_remote_dependencies = other_running_remote_dependencies.union(
            installed_remote_dependencies
        )
    non_shared_remote_dependencies = remote_dependencies.difference(
        other_running_remote_dependencies
    )
    non_shared_remote_dependencies = {
        dependency
        for dependency in non_shared_remote_dependencies
        if dependency.service_name not in base_running_service_names
    }
    return non_shared_remote_dependencies


def get_installed_remote_dependencies(
    dependencies: list[Dependency],
) -> set[InstalledRemoteDependency]:
    return _get_installed_remote_dependencies(dependencies, ancestors=())


def _get_installed_remote_dependencies(
    dependencies: list[Dependency], ancestors: tuple[str, ...]
) -> set[InstalledRemoteDependency]:
    installed_dependencies: set[InstalledRemoteDependency] = set()
    for remote_config in _get_remote_configs(dependencies):
        dependency_repo_dir = os.path.join(
            DEVSERVICES_DEPENDENCIES_CACHE_DIR,
            DEPENDENCY_CONFIG_VERSION,
            remote_config.repo_name,
        )
        if not verify_local_dependency(remote_config):
            # TODO: what should we do if the local dependency isn't installed correctly?
            raise DependencyNotInstalledError(
                repo_name=remote_config.repo_name,
                repo_link=remote_config.repo_link,
                branch=remote_config.branch,
            )
        try:
            service_config = load_service_config_from_file(dependency_repo_dir)
        except (ConfigNotFoundError, ConfigParseError, ConfigValidationError) as e:
            raise InvalidDependencyConfigError(
                repo_name=remote_config.repo_name,
                repo_link=remote_config.repo_link,
                branch=remote_config.branch,
            ) from e
        raise_if_dependency_cycle(ancestors, service_config.service_name)
        installed_dependencies.add(
            InstalledRemoteDependency(
                service_name=service_config.service_name,
                repo_path=dependency_repo_dir,
                mode=remote_config.mode,
            )
        )
        installed_dependencies |= _get_installed_remote_dependencies(
            _get_active_nested_dependencies(service_config, remote_config.mode),
            (*ancestors, service_config.service_name),
        )

    return installed_dependencies


def install_dependencies(
    dependencies: list[Dependency],
) -> set[InstalledRemoteDependency]:
    remote_configs = _get_remote_configs(dependencies)

    # Short circuit to avoid doing unnecessary work
    if len(remote_configs) == 0:
        return set()

    os.makedirs(DEVSERVICES_DEPENDENCIES_CACHE_DIR, exist_ok=True)

    installed_dependencies: set[InstalledRemoteDependency] = set()
    fetched: set[tuple[str, str, str]] = set()

    with ThreadPoolExecutor() as executor:
        futures = [
            executor.submit(install_dependency, dependency, fetched)
            for dependency in remote_configs
        ]
        for future in as_completed(futures):
            try:
                nested_installed_dependencies = future.result()
                installed_dependencies = installed_dependencies.union(
                    nested_installed_dependencies
                )
            except DependencyError as e:
                raise e
    return installed_dependencies


def install_dependency(
    dependency: RemoteConfig,
    fetched: set[tuple[str, str, str]] | None = None,
    ancestors: tuple[str, ...] = (),
) -> set[InstalledRemoteDependency]:
    # Shared dependencies (e.g. kafka) appear under several services, with or without .git; fetch each once per install
    if fetched is None:
        fetched = set()
    fetch_key = (
        dependency.repo_name,
        dependency.repo_link.rstrip("/").removesuffix(".git"),
        dependency.branch,
    )
    dependency_repo_dir = os.path.join(
        DEVSERVICES_DEPENDENCIES_CACHE_DIR,
        DEPENDENCY_CONFIG_VERSION,
        dependency.repo_name,
    )

    sentry_logger.info(
        "Installing dependency",
        extra={
            "repo_name": dependency.repo_name,
            "repo_link": dependency.repo_link,
            "branch": dependency.branch,
            "mode": dependency.mode,
        },
    )

    os.makedirs(DEVSERVICES_DEPENDENCIES_CACHE_DIR, exist_ok=True)

    # Ensure that only one process is installing a specific dependency at a time
    # TODO: This is a very broad lock, we should consider making it more granular to enable faster installs
    # TODO: Ideally we would simply not re-install something that is being currently being installed or was recently installed
    lock_path = os.path.join(
        DEVSERVICES_DEPENDENCIES_CACHE_DIR, f"{dependency.repo_name}.lock"
    )
    with lock(lock_path):
        if fetch_key not in fetched:
            _fetch_dependency(dependency, dependency_repo_dir)
            fetched.add(fetch_key)

        if not verify_local_dependency(dependency):
            # TODO: what should we do if the local dependency isn't installed correctly?
            raise DependencyNotInstalledError(
                repo_name=dependency.repo_name,
                repo_link=dependency.repo_link,
                branch=dependency.branch,
            )

        # Once the dependency is installed, install its dependencies (recursively)
        try:
            installed_config = load_service_config_from_file(dependency_repo_dir)
        except (ConfigNotFoundError, ConfigParseError, ConfigValidationError) as e:
            # TODO: This happens when the dependency has an invalid config
            raise InvalidDependencyConfigError(
                repo_name=dependency.repo_name,
                repo_link=dependency.repo_link,
                branch=dependency.branch,
            ) from e

    raise_if_dependency_cycle(ancestors, installed_config.service_name)
    active_nested_dependencies = _get_active_nested_dependencies(
        installed_config, dependency.mode
    )
    nested_remote_configs = _get_remote_configs(active_nested_dependencies)

    installed_dependencies: set[InstalledRemoteDependency] = set(
        [
            InstalledRemoteDependency(
                service_name=installed_config.service_name,
                repo_path=dependency_repo_dir,
                mode=dependency.mode,
            )
        ]
    )

    with ThreadPoolExecutor() as nested_executor:
        nested_futures = [
            nested_executor.submit(
                install_dependency,
                nested_remote_config,
                fetched,
                (*ancestors, installed_config.service_name),
            )
            for nested_remote_config in nested_remote_configs
        ]
        for nested_future in as_completed(nested_futures):
            try:
                nested_installed_dependencies = nested_future.result()
                installed_dependencies = installed_dependencies.union(
                    nested_installed_dependencies
                )
            except DependencyError as e:
                raise e
    return installed_dependencies


def _is_retryable_download_error(e: BaseException) -> bool:
    # GitHub's API intermittently returns 5xx (and 429 when throttled). Those
    # are worth retrying; other HTTP errors (404, 401, 403) won't fix themselves.
    if isinstance(e, urllib.error.HTTPError):
        status = e.code
    elif isinstance(e, GitHubTokenRejectedError):
        status = e.status
    else:
        return True
    return status >= 500 or status == 429


def _fetch_dependency(
    dependency: RemoteConfig,
    dependency_repo_dir: str,
) -> None:
    sentry_logger.info(
        "Fetching dependency",
        extra={
            "repo_name": dependency.repo_name,
            "repo_link": dependency.repo_link,
            "branch": dependency.branch,
        },
    )
    try:
        repo_path = github.parse_repo_path(dependency.repo_link)
    except ValueError as e:
        raise DependencyError(
            repo_name=dependency.repo_name,
            repo_link=dependency.repo_link,
            branch=dependency.branch,
        ) from e

    zip_url = github.zipball_url(repo_path, dependency.branch)

    try:
        zip_data = io.BytesIO(
            retry(
                lambda: github.download(zip_url, DOWNLOAD_TIMEOUT),
                retries=5,
                delay=1.0,
                backoff=2.0,
                exceptions=(OSError, GitHubTokenRejectedError),
                should_retry=_is_retryable_download_error,
            )
        )
    except (OSError, ValueError, GitHubTokenRejectedError) as e:
        raise DependencyError(
            repo_name=dependency.repo_name,
            repo_link=dependency.repo_link,
            branch=dependency.branch,
        ) from e

    try:
        with zipfile.ZipFile(zip_data) as zf:
            names = zf.namelist()
            if not names:
                raise DependencyError(
                    repo_name=dependency.repo_name,
                    repo_link=dependency.repo_link,
                    branch=dependency.branch,
                )
            # GitHub zips always have a single top-level directory: "owner-repo-sha/"
            prefix = names[0].split("/")[0] + "/"
            devservices_prefix = f"{prefix}{DEVSERVICES_DIR_NAME}/"
            to_extract = [
                name
                for name in names
                if name.startswith(devservices_prefix) and not name.endswith("/")
            ]
            if not to_extract:
                raise DependencyError(
                    repo_name=dependency.repo_name,
                    repo_link=dependency.repo_link,
                    branch=dependency.branch,
                )

            if os.path.exists(dependency_repo_dir):
                shutil.rmtree(dependency_repo_dir)
            os.makedirs(dependency_repo_dir)

            for name in to_extract:
                relative_path = name[len(prefix) :]
                target = os.path.join(dependency_repo_dir, relative_path)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with zf.open(name) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
    except (zipfile.BadZipFile, OSError) as e:
        raise DependencyError(
            repo_name=dependency.repo_name,
            repo_link=dependency.repo_link,
            branch=dependency.branch,
        ) from e


def _get_active_nested_dependencies(
    service_config: ServiceConfig, mode: str
) -> list[Dependency]:
    if mode not in service_config.modes:
        raise ModeDoesNotExistError(
            service_name=service_config.service_name,
            mode=mode,
            available_modes=list(service_config.modes.keys()),
        )
    return [
        dependency
        for dependency_name, dependency in service_config.dependencies.items()
        if dependency_name in service_config.modes[mode]
    ]


def _get_remote_configs(dependencies: list[Dependency]) -> list[RemoteConfig]:
    return [
        dependency.remote
        for dependency in dependencies
        if _has_remote_config(dependency.remote)
    ]


def _has_remote_config(remote_config: RemoteConfig | None) -> TypeGuard[RemoteConfig]:
    return remote_config is not None


def get_remote_dependency_config(remote_config: RemoteConfig) -> ServiceConfig:
    dependency_repo_dir = os.path.join(
        DEVSERVICES_DEPENDENCIES_CACHE_DIR,
        DEPENDENCY_CONFIG_VERSION,
        remote_config.repo_name,
    )
    return load_service_config_from_file(dependency_repo_dir)


def construct_dependency_graph(service: Service, modes: list[str]) -> DependencyGraph:
    dependency_graph = DependencyGraph()

    def _construct_dependency_graph(
        service_config: ServiceConfig, modes: list[str], ancestors: tuple[str, ...]
    ) -> None:
        raise_if_dependency_cycle(ancestors, service_config.service_name)
        service_mode_dependencies = set()
        for mode in modes:
            service_mode_dependencies.update(service_config.modes.get(mode, []))
        for dependency_name, dependency in service_config.dependencies.items():
            # Skip the dependency if it's not in the modes (since it may not be installed and we don't care about it)
            if dependency_name not in service_mode_dependencies:
                continue
            dependency_graph.add_edge(
                DependencyNode(
                    name=service_config.service_name,
                    dependency_type=DependencyType.SERVICE,
                ),
                DependencyNode(
                    name=dependency_name, dependency_type=dependency.dependency_type
                ),
            )
            if _has_remote_config(dependency.remote):
                dependency_config = get_remote_dependency_config(dependency.remote)
                _construct_dependency_graph(
                    dependency_config,
                    [dependency.remote.mode],
                    (*ancestors, service_config.service_name),
                )

    _construct_dependency_graph(service.config, modes, ancestors=())
    return dependency_graph
