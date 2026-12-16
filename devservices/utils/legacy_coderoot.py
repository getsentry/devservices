"""Legacy: find the repositories of services that devservices started before it recorded them.

Before state schema version 1, devservices found a service by scanning the
coderoot that devenv sets in ~/.config/sentry-devenv/config.ini. Delete this
module when no state database older than schema version 1 remains.
"""

from __future__ import annotations

import configparser
import os
from collections.abc import Collection

from devservices.configs.service_config import load_service_config_from_file
from devservices.exceptions import ConfigError

DEVENV_CONFIG_PATH = os.path.join("~", ".config", "sentry-devenv", "config.ini")
DEVENV_DEFAULT_CODEROOT = os.path.join("~", "code")


def find_repos_in_devenv_coderoot(service_names: Collection[str]) -> dict[str, str]:
    """Return the repository under devenv's coderoot of each named service that has one."""
    wanted = {name.lower(): name for name in service_names}
    coderoot = devenv_coderoot()
    try:
        entries = sorted(os.listdir(coderoot))
    except OSError:
        return {}
    found: dict[str, str] = {}
    for entry in entries:
        repo_path = os.path.join(coderoot, entry)
        try:
            service_config = load_service_config_from_file(repo_path)
        except (ConfigError, OSError):
            continue
        name = wanted.get(service_config.service_name.lower())
        if name is not None and name not in found:
            found[name] = repo_path
    return found


def devenv_coderoot() -> str:
    """Return the coderoot from devenv's config, or devenv's default, ~/code."""
    parser = configparser.ConfigParser()
    try:
        parser.read(os.path.expanduser(DEVENV_CONFIG_PATH))
    except configparser.Error:
        return os.path.expanduser(DEVENV_DEFAULT_CODEROOT)
    coderoot = parser.get("devenv", "coderoot", fallback="") or DEVENV_DEFAULT_CODEROOT
    return os.path.expanduser(coderoot)
