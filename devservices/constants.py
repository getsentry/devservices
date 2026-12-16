from __future__ import annotations

import os
from datetime import timedelta
from enum import StrEnum


class Color:
    RED = "\033[0;31m"
    GREEN = "\033[0;32m"
    YELLOW = "\033[0;33m"
    BLUE = "\033[0;34m"
    BOLD = "\033[1m"
    UNDERLINE = "\033[4m"
    NEGATIVE = "\033[7m"
    RESET = "\033[0m"


class DependencyType(StrEnum):
    SERVICE = "service"
    COMPOSE = "compose"
    SUPERVISOR = "supervisor"


# Any installed Docker Compose at or above the minimum is used as is. The install
# version is only downloaded when Compose is missing or older than the minimum.
MINIMUM_DOCKER_COMPOSE_VERSION = "2.29.7"
DOCKER_COMPOSE_INSTALL_VERSION = "5.8.1"
# SHA-256 of each release asset of DOCKER_COMPOSE_INSTALL_VERSION, from the release's checksums.txt
DOCKER_COMPOSE_INSTALL_SHA256 = {
    "docker-compose-darwin-aarch64": "775ddf9cfad37b21a29dd83707481d3806c2a83ed2139bc5f19543857d341d81",
    "docker-compose-darwin-x86_64": "59ddcb7f6a077b2b11b361fca4c62a1de20fd44054ec6c98188c9bb993db4fbb",
    "docker-compose-linux-aarch64": "e169103deb35aa6633a78eca0a2a0658275d573dd689a33c839c71badfa00cce",
    "docker-compose-linux-x86_64": "cf2713394ca63900da5d00e0be12045634cea93a504e1ab2f2ae24eed7f2d359",
}
DEVSERVICES_DIR_NAME = "devservices"
CONFIG_FILE_NAME = "config.yml"
DOCKER_CONFIG_DIR = os.environ.get("DOCKER_CONFIG", os.path.expanduser("~/.docker"))
DOCKER_USER_PLUGIN_DIR = os.path.join(DOCKER_CONFIG_DIR, "cli-plugins/")

DEVSERVICES_CACHE_DIR = os.path.expanduser("~/.cache/sentry-devservices")
DEVSERVICES_LOCAL_DIR = os.path.expanduser("~/.local/share/sentry-devservices")
DEVSERVICES_DEPENDENCIES_CACHE_DIR = os.path.join(DEVSERVICES_CACHE_DIR, "dependencies")
DEVSERVICES_DEPENDENCIES_CACHE_DIR_KEY = "DEVSERVICES_DEPENDENCIES_CACHE_DIR"
DEVSERVICES_SUPERVISOR_CONFIG_DIR = os.path.join(DEVSERVICES_LOCAL_DIR, "supervisor")
STATE_DB_FILE = os.path.join(DEVSERVICES_LOCAL_DIR, "state")
DEVSERVICES_ORCHESTRATOR_LABEL = "orchestrator=devservices"

DEPENDENCY_CONFIG_VERSION = "v1"

DEVSERVICES_RELEASES_URL = (
    "https://api.github.com/repos/getsentry/devservices/releases/latest"
)

DOCKER_COMPOSE_DOWNLOAD_URL = "https://github.com/docker/compose/releases/download"

BINARY_PERMISSIONS = 0o755
# Seconds a download may stall (connecting or between reads) before the attempt
# is abandoned and retried.
DOWNLOAD_TIMEOUT = 15
MAX_LOG_LINES = "100"
LOGGER_NAME = "devservices"
DOCKER_NETWORK_NAME = "devservices"

# Latest Version Cache
DEVSERVICES_LATEST_VERSION_CACHE_FILE = os.path.join(
    DEVSERVICES_CACHE_DIR, "latest_version.txt"
)
DEVSERVICES_LATEST_VERSION_CACHE_TTL = timedelta(minutes=15)
# Healthcheck timeout set to 3 minutes to account for slow healthchecks
HEALTHCHECK_TIMEOUT = 180
HEALTHCHECK_INTERVAL = 1
SUPERVISOR_TIMEOUT = 10
