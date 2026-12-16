from __future__ import annotations

import concurrent.futures
import json
import os
import subprocess
from argparse import ArgumentParser
from argparse import Namespace
from argparse import _SubParsersAction
from datetime import timedelta
from typing import Literal
from typing import TextIO
from typing import TypedDict

from sentry_sdk import capture_exception

from devservices.constants import CONFIG_FILE_NAME
from devservices.constants import DEPENDENCY_CONFIG_VERSION
from devservices.constants import DEVSERVICES_DEPENDENCIES_CACHE_DIR
from devservices.constants import DEVSERVICES_DEPENDENCIES_CACHE_DIR_KEY
from devservices.constants import DEVSERVICES_DIR_NAME
from devservices.constants import Color
from devservices.constants import DependencyType
from devservices.exceptions import ConfigError
from devservices.exceptions import ConfigNotFoundError
from devservices.exceptions import DependencyError
from devservices.exceptions import DockerComposeError
from devservices.exceptions import ServiceNotFoundError
from devservices.exceptions import SupervisorConfigError
from devservices.utils.console import Console
from devservices.utils.dependencies import DependencyGraph
from devservices.utils.dependencies import DependencyNode
from devservices.utils.dependencies import InstalledRemoteDependency
from devservices.utils.dependencies import construct_dependency_graph
from devservices.utils.dependencies import install_and_verify_dependencies
from devservices.utils.docker_compose import get_docker_compose_commands_to_run
from devservices.utils.docker_compose import run_cmd
from devservices.utils.json_output import add_json_argument
from devservices.utils.json_output import json_command
from devservices.utils.json_output import json_requested
from devservices.utils.json_output import write_json
from devservices.utils.services import Service
from devservices.utils.services import find_matching_service
from devservices.utils.services import get_active_service_names
from devservices.utils.state import ServiceRuntime
from devservices.utils.state import ServiceState
from devservices.utils.state import State
from devservices.utils.state import StateTables
from devservices.utils.supervisor import ProcessInfo
from devservices.utils.supervisor import SupervisorManager

BASE_INDENTATION = "  "


class ServiceStatusOutput(TypedDict):
    Service: str
    Name: str
    State: str
    Health: str
    RunningFor: str
    Publishers: list[Ports]


class Ports(TypedDict):
    URL: str
    PublishedPort: int
    TargetPort: int
    Protocol: str


class PortMapping(TypedDict):
    host_ip: str
    host_port: int
    container_port: int
    protocol: str


class ContainerStatus(TypedDict):
    """A Docker Compose service. status is None when docker compose ps does not list it."""

    name: str
    type: Literal["container"]
    container_name: str | None
    status: str | None
    health: str | None
    running_for: str | None
    ports: list[PortMapping]


class ProcessStatus(TypedDict):
    """A supervisor program. status is None when supervisor does not know the program."""

    name: str
    type: Literal["process"]
    status: str | None
    pid: int | None
    uptime_seconds: int | None


class ServiceStatus(TypedDict):
    """A devservices service.

    status is None for a containerized dependency, which devservices does not
    start standalone. dependencies is None when the status does not cover them.
    """

    name: str
    type: Literal["service"]
    runtime: ServiceRuntime
    status: ServiceState | None
    dependencies: list[DependencyStatus] | None


DependencyStatus = ServiceStatus | ContainerStatus | ProcessStatus


def add_parser(subparsers: _SubParsersAction[ArgumentParser]) -> None:
    parser = subparsers.add_parser("status", help="View status of a service")
    parser.add_argument(
        "service_name",
        help="Name of the service to view status for",
        nargs="?",
        default=None,
    )
    add_json_argument(parser)
    parser.set_defaults(func=status)


@json_command
def status(args: Namespace, stdout: TextIO) -> None:
    """Get the status of a specified service."""
    console = Console()
    service_name = args.service_name
    try:
        service = find_matching_service(
            service_name, config_path=getattr(args, "config", None)
        )
    except ConfigNotFoundError as e:
        capture_exception(e)
        console.failure(
            f"{str(e)}. Please specify a service (i.e. `devservices status sentry`) or run the command from a directory with a devservices configuration."
        )
        exit(1)
    except ConfigError as e:
        capture_exception(e)
        console.failure(str(e))
        exit(1)
    except ServiceNotFoundError as e:
        console.failure(str(e))
        exit(1)

    active_services = get_active_service_names()
    if service.name not in active_services:
        console.warning(f"Status unavailable. {service.name} is not running standalone")
        if json_requested(args):
            write_json(
                stdout,
                ServiceStatus(
                    name=service.name,
                    type="service",
                    runtime=ServiceRuntime.LOCAL,
                    status=ServiceState.STOPPED,
                    dependencies=None,
                ),
            )
        return  # Since exit(0) is captured as an internal_error by sentry

    config_file_path = os.path.join(
        service.repo_path, DEVSERVICES_DIR_NAME, CONFIG_FILE_NAME
    )
    process_statuses = {}

    try:
        supervisor_manager = SupervisorManager(service.name, config_file_path)
        process_statuses = supervisor_manager.get_all_process_info()
    except SupervisorConfigError as e:
        capture_exception(e)
        console.failure(str(e))
        exit(1)

    try:
        service_status = get_status_for_service(service, process_statuses)
    except DependencyError as de:
        capture_exception(de)
        console.failure(
            f"{str(de)}. If this error persists, try running `devservices purge`"
        )
        exit(1)
    except DockerComposeError as dce:
        capture_exception(dce)
        console.failure(f"Failed to get status for {service.name}: {dce.stderr}")
        exit(1)

    if json_requested(args):
        write_json(stdout, service_status)
    else:
        console.info(render_status(service_status))


def get_status_for_service(
    service: Service, process_statuses: dict[str, ProcessInfo]
) -> ServiceStatus:
    state = State()

    modes = service.config.modes

    starting_modes = set(
        state.get_active_modes_for_service(service.name, StateTables.STARTING_SERVICES)
    )
    started_modes = set(
        state.get_active_modes_for_service(service.name, StateTables.STARTED_SERVICES)
    )
    active_modes = starting_modes.union(started_modes)
    mode_dependencies = set()
    for active_mode in active_modes:
        active_mode_dependencies = modes.get(active_mode, [])
        mode_dependencies.update(active_mode_dependencies)

    remote_dependencies = install_and_verify_dependencies(service)

    dependency_graph = construct_dependency_graph(service, list(active_modes))

    status_json_results = get_status_json_results(
        service, remote_dependencies, list(mode_dependencies)
    )

    docker_compose_service_to_status = parse_docker_compose_status(status_json_results)
    service_state = (
        ServiceState.STARTING
        if service.name in state.get_service_entries(StateTables.STARTING_SERVICES)
        else ServiceState.STARTED
    )
    return build_service_status(
        service.name,
        process_statuses,
        dependency_graph,
        docker_compose_service_to_status,
        runtime=ServiceRuntime.LOCAL,
        status=service_state,
    )


def get_status_json_results(
    service: Service,
    remote_dependencies: set[InstalledRemoteDependency],
    mode_dependencies: list[str],
) -> list[subprocess.CompletedProcess[str]]:
    relative_local_dependency_directory = os.path.relpath(
        os.path.join(DEVSERVICES_DEPENDENCIES_CACHE_DIR, DEPENDENCY_CONFIG_VERSION),
        service.repo_path,
    )
    service_config_file_path = os.path.join(
        service.repo_path, DEVSERVICES_DIR_NAME, CONFIG_FILE_NAME
    )
    # Set the environment variable for the local dependencies directory to be used by docker compose
    current_env = os.environ.copy()
    current_env[DEVSERVICES_DEPENDENCIES_CACHE_DIR_KEY] = (
        relative_local_dependency_directory
    )
    docker_compose_commands = get_docker_compose_commands_to_run(
        service=service,
        remote_dependencies=list(remote_dependencies),
        current_env=current_env,
        command="ps",
        options=["--format", "json"],
        service_config_file_path=service_config_file_path,
        mode_dependencies=mode_dependencies,
    )

    cmd_outputs = []

    with concurrent.futures.ThreadPoolExecutor() as executor:
        futures = [
            executor.submit(run_cmd, cmd.full_command, current_env)
            for cmd in docker_compose_commands
        ]
        for future in concurrent.futures.as_completed(futures):
            cmd_outputs.append(future.result())

    return cmd_outputs


def build_service_status(
    service_name: str,
    process_statuses: dict[str, ProcessInfo],
    dependency_graph: DependencyGraph,
    docker_compose_service_to_status: dict[str, ServiceStatusOutput],
    runtime: ServiceRuntime,
    status: ServiceState | None,
) -> ServiceStatus:
    state = State()
    services_with_local_runtime = state.get_services_by_runtime(ServiceRuntime.LOCAL)

    dependency_statuses: list[DependencyStatus] = []
    for dependency in sorted(
        dependency_graph.graph[
            DependencyNode(name=service_name, dependency_type=DependencyType.SERVICE)
        ],
        key=lambda d: (d.dependency_type.value, d.name),
    ):
        if dependency.name in services_with_local_runtime:
            dependency_statuses.append(build_local_service_status(dependency))
        elif len(dependency_graph.graph[dependency]) > 0:
            dependency_statuses.append(
                build_service_status(
                    dependency.name,
                    process_statuses,
                    dependency_graph,
                    docker_compose_service_to_status,
                    runtime=ServiceRuntime.CONTAINERIZED,
                    status=None,
                )
            )
        else:
            dependency_statuses.append(
                build_dependency_status(
                    dependency, process_statuses, docker_compose_service_to_status
                )
            )

    return ServiceStatus(
        name=service_name,
        type="service",
        runtime=runtime,
        status=status,
        dependencies=dependency_statuses,
    )


def build_local_service_status(dependency: DependencyNode) -> ServiceStatus:
    """Status of a dependency that runs locally, which devservices starts standalone."""
    state = State()
    starting_services = set(state.get_service_entries(StateTables.STARTING_SERVICES))
    started_services = set(state.get_service_entries(StateTables.STARTED_SERVICES))

    if dependency.name in started_services:
        try:
            service_with_local_runtime = find_matching_service(dependency.name)
        except (ConfigError, ServiceNotFoundError) as e:
            capture_exception(e)
            return _service_status_without_dependencies(
                dependency.name, ServiceState.STARTED
            )
        return get_status_for_service(service_with_local_runtime, {})
    if dependency.name in starting_services:
        return _service_status_without_dependencies(
            dependency.name, ServiceState.STARTING
        )
    return _service_status_without_dependencies(dependency.name, ServiceState.STOPPED)


def _service_status_without_dependencies(
    service_name: str, status: ServiceState
) -> ServiceStatus:
    return ServiceStatus(
        name=service_name,
        type="service",
        runtime=ServiceRuntime.LOCAL,
        status=status,
        dependencies=None,
    )


def parse_docker_compose_status(
    status_json_results: list[subprocess.CompletedProcess[str]],
) -> dict[str, ServiceStatusOutput]:
    """Parse the JSON output from docker-compose status command."""
    docker_compose_service_to_status: dict[str, ServiceStatusOutput] = {}
    for status_json in status_json_results:
        if not status_json.stdout:
            continue
        docker_compose_service_status_output = status_json.stdout.split("\n")[:-1]
        for docker_compose_service_status in docker_compose_service_status_output:
            docker_compose_service_status_json = json.loads(
                docker_compose_service_status
            )
            compose_service = docker_compose_service_status_json["Service"]
            docker_compose_service_to_status[compose_service] = (
                docker_compose_service_status_json
            )

    return docker_compose_service_to_status


def build_dependency_status(
    dependency: DependencyNode,
    process_statuses: dict[str, ProcessInfo],
    docker_compose_service_to_status: dict[str, ServiceStatusOutput],
) -> ContainerStatus | ProcessStatus:
    if dependency.dependency_type == DependencyType.SUPERVISOR:
        process_info = process_statuses.get(dependency.name)
        if process_info is None:
            return ProcessStatus(
                name=dependency.name,
                type="process",
                status=None,
                pid=None,
                uptime_seconds=None,
            )
        return ProcessStatus(
            name=dependency.name,
            type="process",
            status=process_info["state_name"].lower(),
            pid=process_info["pid"] if process_info["pid"] > 0 else None,
            uptime_seconds=process_info["uptime"],
        )

    service_status = docker_compose_service_to_status.get(dependency.name)
    if service_status is None:
        return ContainerStatus(
            name=dependency.name,
            type="container",
            container_name=None,
            status=None,
            health=None,
            running_for=None,
            ports=[],
        )
    return ContainerStatus(
        name=dependency.name,
        type="container",
        container_name=service_status.get("Name"),
        status=service_status.get("State"),
        health=service_status.get("Health"),
        running_for=service_status.get("RunningFor"),
        ports=[
            PortMapping(
                host_ip=port["URL"],
                host_port=port["PublishedPort"],
                container_port=port["TargetPort"],
                protocol=port["Protocol"],
            )
            for port in service_status.get("Publishers", [])
        ],
    )


def render_status(node: DependencyStatus, indentation: str = "") -> str:
    """Render a status tree as the text that `devservices status` prints."""
    detail_indentation = indentation + BASE_INDENTATION
    output = [f"{indentation}{Color.BOLD}{node['name']}{Color.RESET}:"]
    if node["type"] == "service":
        output.append(f"{detail_indentation}Type: service")
        if node["dependencies"] is None:
            status_text = (
                "starting" if node["status"] == ServiceState.STARTING else "N/A"
            )
            output.append(f"{detail_indentation}Status: {status_text}")
            output.append(f"{detail_indentation}Runtime: {node['runtime']}")
        else:
            output.append(f"{detail_indentation}Runtime: {node['runtime']}")
            output.extend(
                render_status(dependency, detail_indentation)
                for dependency in node["dependencies"]
            )
    elif node["type"] == "process":
        output.append(f"{detail_indentation}Type: process")
        if node["status"] is None:
            output.append(f"{detail_indentation}Status: N/A (process not found)")
        else:
            uptime = (
                "N/A"
                if node["uptime_seconds"] is None
                else format_uptime(node["uptime_seconds"])
            )
            output.extend(
                f"{detail_indentation}{detail}"
                for detail in [
                    f"Status: {node['status']}",
                    f"PID: {node['pid'] if node['pid'] is not None else 'N/A'}",
                    f"Uptime: {uptime}",
                ]
            )
    else:
        output.append(f"{detail_indentation}Type: container")
        if node["status"] is None:
            output.append(f"{detail_indentation}Status: N/A")
        else:
            output.extend(
                f"{detail_indentation}{detail}"
                for detail in [
                    f"Status: {node['status']}",
                    f"Health: {format_health(node['health'] or 'N/A')}",
                    f"Container: {node['container_name'] or 'N/A'}",
                    f"Uptime: {node['running_for'] or 'N/A'}",
                ]
            )
            if node["ports"]:
                output.append(f"{detail_indentation}Ports:")
                output.extend(
                    f"{detail_indentation}{BASE_INDENTATION}{port['host_ip']}:{port['host_port']} -> {port['container_port']}/{port['protocol']}"
                    for port in node["ports"]
                )
    return "\n".join(output)


def format_health(health: str) -> str:
    """Format the health status for display."""
    color = (
        Color.GREEN
        if health.lower() == "healthy"
        else Color.RED
        if health.lower() == "unhealthy"
        else Color.YELLOW
    )
    return f"{color}{health}{Color.RESET}"


def format_uptime(uptime_seconds: int) -> str:
    """Format uptime seconds into a human-readable string."""
    SECONDS_PER_MINUTE = 60
    SECONDS_PER_HOUR = 60 * SECONDS_PER_MINUTE

    td = timedelta(seconds=uptime_seconds)
    days = td.days
    hours, remainder = divmod(td.seconds, SECONDS_PER_HOUR)
    minutes, seconds = divmod(remainder, SECONDS_PER_MINUTE)

    if days > 0:
        return f"{days}d {hours}h {minutes}m {seconds}s"
    elif hours > 0:
        return f"{hours}h {minutes}m {seconds}s"
    elif minutes > 0:
        return f"{minutes}m {seconds}s"
    else:
        return f"{seconds}s"
