from __future__ import annotations

import configparser
import http.client
import os
import socket
import subprocess
import time
import xmlrpc.client
from enum import IntEnum
from typing import TypedDict

import yaml
from sentry_sdk import capture_exception
from supervisor.options import ServerOptions

from devservices.constants import DEVSERVICES_SUPERVISOR_CONFIG_DIR
from devservices.constants import SUPERVISOR_TIMEOUT
from devservices.exceptions import SupervisorConfigError
from devservices.exceptions import SupervisorConnectionError
from devservices.exceptions import SupervisorError
from devservices.exceptions import SupervisorProcessError
from devservices.utils.console import Console


class SupervisorProcessState(IntEnum):
    """
    Supervisor process states.

    https://supervisord.org/subprocess.html#process-states
    """

    STOPPED = 0
    STARTING = 10
    RUNNING = 20
    BACKOFF = 30
    STOPPING = 40
    EXITED = 100
    FATAL = 200
    UNKNOWN = 1000


class SupervisorDaemonState(IntEnum):
    """
    Supervisor daemon states.

    https://supervisord.org/api.html#supervisor.rpcinterface.SupervisorNamespaceRPCInterface.getState
    """

    FATAL = 2
    RUNNING = 1
    RESTARTING = 0
    SHUTDOWN = -1


class SupervisorFaultCode(IntEnum):
    """
    Supervisor XML-RPC fault codes.

    https://supervisord.org/api.html#xml-rpc-api-documentation
    """

    ALREADY_STARTED = 60
    NOT_RUNNING = 70


class UnixSocketHTTPConnection(http.client.HTTPConnection):
    """HTTP connection over Unix sockets."""

    def __init__(self, path: str) -> None:
        super().__init__("localhost")
        self.unix_path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(self.unix_path)


class UnixSocketTransport(xmlrpc.client.Transport):
    """Transport for XML-RPC over Unix sockets. Interfaces between the XML-RPC client and the HTTP connection over Unix sockets."""

    def __init__(self, socket_path: str) -> None:
        super().__init__()
        self.socket_path = socket_path

    def make_connection(
        self, host: str | tuple[str, dict[str, str]]
    ) -> UnixSocketHTTPConnection:
        return UnixSocketHTTPConnection(self.socket_path)


class ProcessInfo(TypedDict):
    """Status information for a supervisor process."""

    name: str
    state: int
    state_name: str
    description: str
    pid: int
    uptime: int
    start_time: int
    stop_time: int
    group: str


type ProgramData = dict[str, dict[str, object]]


# Default values for supervisor program configuration
SUPERVISOR_PROGRAM_DEFAULTS = {
    "autostart": "false",
    "autorestart": "true",
}


def _decode_programs_data(raw: object, config_path: str) -> ProgramData:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise SupervisorConfigError(f"x-programs in {config_path} must be a mapping")
    programs_data: ProgramData = {}
    for program_name, program_config in raw.items():
        if not isinstance(program_name, str) or not isinstance(program_config, dict):
            raise SupervisorConfigError(
                f"Program {program_name!r} in {config_path} must be a mapping of supervisor options"
            )
        options: dict[str, object] = {}
        for option, value in program_config.items():
            if not isinstance(option, str):
                raise SupervisorConfigError(
                    f"Program {program_name!r} in {config_path} must be a mapping of supervisor options"
                )
            options[option] = value
        programs_data[program_name] = options
    return programs_data


class SupervisorManager:
    def __init__(
        self,
        service_name: str,
        service_config_path: str,
    ) -> None:
        self.service_name = service_name
        self.socket_path = os.path.join(
            DEVSERVICES_SUPERVISOR_CONFIG_DIR, f"{service_name}.sock"
        )

        if os.path.exists(service_config_path):
            with open(service_config_path, "r", encoding="utf-8") as stream:
                config = yaml.safe_load(stream)
        else:
            raise SupervisorConfigError(f"Config file {service_config_path} not found")

        if config is None:
            raise SupervisorConfigError(f"Config file {service_config_path} is empty")

        programs_data = _decode_programs_data(
            config.get("x-programs"), service_config_path
        )

        self.has_programs = len(programs_data.keys()) > 0

        self.config_file_path = self._generate_config_from_programs_data(programs_data)

    def _generate_config_from_programs_data(self, programs_data: ProgramData) -> str:
        config = configparser.ConfigParser()

        for program_name, program_config in programs_data.items():
            section_name = f"program:{program_name}"
            config[section_name] = {}

            program_config_with_defaults = {
                **SUPERVISOR_PROGRAM_DEFAULTS,
                **program_config,
            }

            for key, value in program_config_with_defaults.items():
                if isinstance(value, bool):
                    config[section_name][key] = str(value).lower()
                else:
                    config[section_name][key] = str(value)

        os.makedirs(DEVSERVICES_SUPERVISOR_CONFIG_DIR, exist_ok=True)

        config["unix_http_server"] = {"file": self.socket_path}

        config["supervisord"] = {
            "pidfile": os.path.join(
                DEVSERVICES_SUPERVISOR_CONFIG_DIR, f"{self.service_name}.pid"
            )
        }

        config["supervisorctl"] = {"serverurl": f"unix://{self.socket_path}"}

        # Required by supervisor to work properly
        config["rpcinterface:supervisor"] = {
            "supervisor.rpcinterface_factory": "supervisor.rpcinterface:make_main_rpcinterface"
        }

        config_file_path = os.path.join(
            DEVSERVICES_SUPERVISOR_CONFIG_DIR, f"{self.service_name}.processes.conf"
        )
        with open(config_file_path, "w") as f:
            config.write(f)

        return config_file_path

    def _get_rpc_client(self) -> xmlrpc.client.ServerProxy:
        """Get or create an XML-RPC client that connects to the supervisor daemon."""
        try:
            # The URI is not used, but is required arg by xmlrpc.client.ServerProxy
            return xmlrpc.client.ServerProxy(
                "http://localhost", transport=UnixSocketTransport(self.socket_path)
            )
        except xmlrpc.client.Fault as e:
            raise SupervisorConnectionError(
                f"Failed to connect to supervisor XML-RPC server: {e.faultString}"
            )
        except xmlrpc.client.ProtocolError as e:
            raise SupervisorConnectionError(
                f"Failed to connect to supervisor XML-RPC server: {e.errmsg}"
            )

    def _is_program_running(self, program_name: str) -> bool:
        try:
            client = self._get_rpc_client()
            process_info = client.supervisor.getProcessInfo(program_name)
            if not isinstance(process_info, dict):
                return False

            state = process_info.get("state")
            if not isinstance(state, int):
                return False
            return state == SupervisorProcessState.RUNNING
        except (
            xmlrpc.client.Fault,
            SupervisorConnectionError,
            socket.error,
            ConnectionRefusedError,
        ):
            # If we can't get the process info, assume it's not running
            return False

    def _wait_for_supervisor_ready(
        self, timeout: int = SUPERVISOR_TIMEOUT, interval: float = 0.5
    ) -> None:
        start_time = time.time()
        while time.time() - start_time < timeout:
            try:
                client = self._get_rpc_client()
                state = client.supervisor.getState()
                # Unfortunately supervisor is untyped, so we need to assert the types
                assert isinstance(state, dict)
                assert "statecode" in state
                if state.get("statecode") == SupervisorDaemonState.RUNNING:
                    return
                time.sleep(interval)
            except (
                SupervisorConnectionError,
                socket.error,
                ConnectionRefusedError,
                xmlrpc.client.Fault,
            ):
                time.sleep(interval)

        raise SupervisorError(
            f"Supervisor didn't become ready within {timeout} seconds"
        )

    def start_supervisor_daemon(self) -> None:
        # Check if supervisor is already running by attempting to connect to it
        try:
            client = self._get_rpc_client()
            client.supervisor.getState()
            # Supervisor is already running, run supervisord update to update config and restart running processes
            # Notes:
            # - xmlrpc.client.reloadConfig does not work well here as config changes don't appear to be reloaded, so we use `supervisorctl update` instead
            # - processes that are edited/added will not be automatically started
            subprocess.run(
                ["supervisorctl", "-c", self.config_file_path, "update"],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

            # Wait for supervisor to be ready after config reload
            self._wait_for_supervisor_ready()
            return
        except (xmlrpc.client.Fault, subprocess.CalledProcessError) as e:
            capture_exception(e, level="info")
            pass
        except (SupervisorConnectionError, socket.error, ConnectionRefusedError):
            # Supervisor is not running, so we need to start it
            pass

        try:
            subprocess.run(["supervisord", "-c", self.config_file_path], check=True)

            # Wait for supervisor to be ready after starting
            self._wait_for_supervisor_ready()
        except subprocess.CalledProcessError as e:
            raise SupervisorError(f"Failed to start supervisor: {str(e)}")
        except FileNotFoundError:
            raise SupervisorError(
                "supervisord command not found. Is supervisor installed?"
            )

    def stop_supervisor_daemon(self) -> None:
        try:
            self._get_rpc_client().supervisor.shutdown()
        except xmlrpc.client.Fault as e:
            raise SupervisorError(f"Failed to stop supervisor: {e.faultString}")
        except (SupervisorConnectionError, socket.error, ConnectionRefusedError):
            # Supervisor is already down, nothing to do
            pass

    def start_process(self, name: str) -> None:
        if self._is_program_running(name):
            return
        try:
            self._get_rpc_client().supervisor.startProcess(name)
        except xmlrpc.client.Fault as e:
            # ALREADY_STARTED is acceptable in concurrent scenarios
            # where multiple threads may attempt to start the same process
            if e.faultCode == SupervisorFaultCode.ALREADY_STARTED:
                return
            raise SupervisorProcessError(
                f"Failed to start process {name}: {e.faultString}"
            )

    def stop_process(self, name: str) -> None:
        if not self._is_program_running(name):
            return
        try:
            self._get_rpc_client().supervisor.stopProcess(name)
        except xmlrpc.client.Fault as e:
            # NOT_RUNNING is acceptable in concurrent scenarios
            # where multiple threads may attempt to stop the same process
            if e.faultCode == SupervisorFaultCode.NOT_RUNNING:
                return
            raise SupervisorProcessError(
                f"Failed to stop process {name}: {e.faultString}"
            )
        except (SupervisorConnectionError, socket.error, ConnectionRefusedError):
            # Supervisor is not available, process is already stopped
            pass

    def get_program_command(self, program_name: str) -> str:
        opts = ServerOptions()
        opts.configfile = self.config_file_path
        opts.process_config()
        for group in opts.process_group_configs:
            for proc in group.process_configs:
                if proc.name == program_name and isinstance(proc.command, str):
                    return proc.command
        raise SupervisorConfigError(f"Program {program_name} not found in config")

    def get_program_logs(self, program_name: str) -> str:
        """Get logs for a supervisor program as text output."""

        try:
            result = subprocess.run(
                [
                    "supervisorctl",
                    "-c",
                    self.config_file_path,
                    "tail",
                    program_name,
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            return result.stdout
        except subprocess.CalledProcessError as e:
            raise SupervisorError(f"Failed to get logs for {program_name}: {str(e)}")

    def tail_program_logs(self, program_name: str) -> None:
        console = Console()

        if not self._is_program_running(program_name):
            console.info(f"Program {program_name} is not running")
            return

        try:
            subprocess.run(
                [
                    "supervisorctl",
                    "-c",
                    self.config_file_path,
                    "tail",
                    "-f",
                    program_name,
                ],
                check=True,
            )
        except subprocess.CalledProcessError as e:
            raise SupervisorError(f"Failed to tail logs for {program_name}: {str(e)}")
        except KeyboardInterrupt:
            # Handle Ctrl+C gracefully when following logs
            pass

    def get_all_process_info(self) -> dict[str, ProcessInfo]:
        """Get status information for all supervisor programs."""
        if not self.has_programs:
            return {}

        try:
            client = self._get_rpc_client()
            client.supervisor.getState()
        except (
            xmlrpc.client.Fault,
            SupervisorConnectionError,
            socket.error,
            ConnectionRefusedError,
        ):
            return {}

        try:
            all_process_info = client.supervisor.getAllProcessInfo()

            # Validate that the response is a list before iterating for typechecking
            if not isinstance(all_process_info, list):
                return {}

        except xmlrpc.client.Fault as e:
            raise SupervisorError(f"Failed to get programs status: {e.faultString}")

        processes_status: dict[str, ProcessInfo] = {}
        for process_info in all_process_info:
            if not isinstance(process_info, dict):
                continue

            name = process_info.get("name", "")
            state = process_info.get("state", SupervisorProcessState.UNKNOWN)
            description = process_info.get("description", "")
            pid = process_info.get("pid", 0)
            group = process_info.get("group", "")
            start_time = process_info.get("start", 0)
            now = process_info.get("now", 0)
            stop_time = process_info.get("stop", 0)
            if not (
                isinstance(name, str)
                and isinstance(state, int)
                and isinstance(description, str)
                and isinstance(pid, int)
                and isinstance(group, str)
                and isinstance(start_time, int)
                and isinstance(now, int)
                and isinstance(stop_time, int)
            ):
                continue

            # Calculate uptime for running processes
            uptime = max(0, now - start_time) if start_time > 0 and now > 0 else 0

            processes_status[name] = {
                "name": name,
                "state": state,
                "state_name": SupervisorProcessState(state).name,
                "description": description,
                "pid": pid,
                "uptime": uptime,
                "start_time": start_time,
                "stop_time": stop_time,
                "group": group,
            }

        return processes_status
