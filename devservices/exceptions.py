from __future__ import annotations


class ServiceNotFoundError(Exception):
    """Raised when a service is not found."""

    pass


class ConfigError(Exception):
    """Base class for configuration-related errors."""

    pass


class ConfigNotFoundError(ConfigError):
    """Raised when a configuration file is not found."""

    pass


class ConfigValidationError(ConfigError):
    """Raised when a configuration file is invalid."""

    pass


class ConfigParseError(ConfigError):
    """Raised when a configuration file cannot be parsed."""

    pass


class BinaryInstallError(Exception):
    """Raised when a binary cannot be installed."""

    pass


class DevservicesUpdateError(BinaryInstallError):
    """Raised when the devservices update fails."""

    pass


class DockerDaemonNotRunningError(Exception):
    """Raised when the Docker daemon is not running."""

    def __str__(self) -> str:
        # TODO: Provide explicit instructions on what to do
        return "Unable to connect to the docker daemon. Is the docker daemon running?"


class ColimaUnhealthyError(Exception):
    """Raised when colima is unhealthy after one recovery restart."""

    def __str__(self) -> str:
        return "colima is still unhealthy after a restart; ask for help in #discuss-dev-infra"


class DockerComposeInstallationError(BinaryInstallError):
    """Raised when the Docker Compose installation fails."""

    pass


class DockerError(Exception):
    """Base class for Docker related errors."""

    def __init__(self, command: str, returncode: int, stdout: str, stderr: str):
        self.command = command
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


# Docker Compose reports these failures of the network, registry credentials,
# and host ports only as text on stderr.
DOCKER_COMPOSE_ENVIRONMENT_FAILURES = (
    "dial tcp",
    "authentication failed",
    "error getting credentials",
    "artifactregistry.repositories.downloadartifacts",
    "port is already allocated",
    "address already in use",
)


class DockerComposeError(DockerError):
    """Base class for Docker Compose related errors."""

    def __str__(self) -> str:
        return f"DockerComposeError: {self.command} returned {self.returncode} error: {self.stderr}"

    @property
    def is_environment_failure(self) -> bool:
        """Whether the network, registry credentials, or a busy host port caused the failure."""
        stderr = (self.stderr or "").lower()
        return any(failure in stderr for failure in DOCKER_COMPOSE_ENVIRONMENT_FAILURES)


class ModeDoesNotExistError(Exception):
    """Raised when a mode does not exist."""

    def __init__(self, service_name: str, mode: str, available_modes: list[str]):
        self.service_name = service_name
        self.mode = mode
        self.available_modes = available_modes

    def __str__(self) -> str:
        # All valid services should have at least one mode, so we don't check for an empty list
        return f"ModeDoesNotExistError: Mode '{self.mode}' does not exist for service '{self.service_name}'.\nAvailable modes: {', '.join(self.available_modes)}"


class DependencyError(Exception):
    """Base class for dependency-related errors."""

    def __init__(
        self, repo_name: str, repo_link: str, branch: str, stderr: str | None = None
    ):
        self.repo_name = repo_name
        self.repo_link = repo_link
        self.branch = branch
        self.stderr = stderr

    def __str__(self) -> str:
        message = (
            f"DependencyError: {self.repo_name} ({self.repo_link}) on {self.branch}"
        )
        if self.__cause__ is not None:
            message += f" ({type(self.__cause__).__name__}: {self.__cause__})"
        return message


class GitHubTokenRejectedError(Exception):
    """Raised when GitHub rejects the token and the download without a token also fails."""

    def __init__(self, token_status: int, status: int, reason: str):
        self.token_status = token_status
        self.status = status
        self.reason = reason

    def __str__(self) -> str:
        return (
            "GitHub rejected the token from GITHUB_TOKEN, GH_TOKEN, or `gh auth token` "
            f"(HTTP {self.token_status}), and the download without a token failed (HTTP {self.status}: "
            f"{self.reason}). Fix or unset GITHUB_TOKEN and GH_TOKEN, or run `gh auth login`."
        )


class InvalidDependencyConfigError(DependencyError):
    """Raised when a dependency's config is invalid."""

    def __str__(self) -> str:
        return f"Invalid config for dependency: {self.repo_name} ({self.repo_link}) on {self.branch}"


class DependencyNotInstalledError(DependencyError):
    """Raised when a dependency is not installed correctly."""

    def __str__(self) -> str:
        return f"Dependency not installed correctly: {self.repo_name} ({self.repo_link}) on {self.branch}"


class CannotToggleNonRemoteServiceError(Exception):
    """Raised when a non-remote service is attempted to be toggled."""

    def __init__(self, service_name: str):
        self.service_name = service_name

    def __str__(self) -> str:
        return f"Cannot toggle {self.service_name} because it is not a remote service. This is likely because of a naming conflict."


class GitError(Exception):
    """Base class for git related errors."""

    def __init__(self, command: str, returncode: int, stderr: str):
        self.command = command
        self.returncode = returncode
        self.stderr = stderr


class ContainerHealthcheckFailedError(Exception):
    """Raised when a container is not healthy."""

    def __init__(self, container_name: str, timeout: int):
        self.container_name = container_name
        self.timeout = timeout

    def __str__(self) -> str:
        return f"Container {self.container_name} did not become healthy within {self.timeout} seconds."


class SupervisorError(Exception):
    """Base exception for supervisor-related errors."""

    pass


class SupervisorConfigError(SupervisorError):
    """Raised when there's an error with the supervisor configuration."""

    pass


class SupervisorConnectionError(SupervisorError):
    """Raised when unable to connect to the supervisor XML-RPC server."""

    pass


class SupervisorProcessError(SupervisorError):
    """Raised when there's an error with a supervisor process."""

    pass


class DependencyCycleError(Exception):
    """Raised when service dependencies form a cycle."""

    def __init__(self, cycle: list[str]) -> None:
        self.cycle = cycle
        super().__init__(f"Dependency cycle detected: {' -> '.join(cycle)}")


def is_environment_error(exc: BaseException) -> bool:
    """Whether exc comes from the user's environment rather than from a devservices bug."""
    if isinstance(exc, (DockerDaemonNotRunningError, ConfigNotFoundError)):
        return True
    return isinstance(exc, DockerComposeError) and exc.is_environment_failure
