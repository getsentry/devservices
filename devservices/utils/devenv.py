from __future__ import annotations

import os
from configparser import ConfigParser

from devenv.constants import home
from devenv.lib.config import read_config


def get_coderoot() -> str:
    """Return devenv's configured coderoot, or ~/code: devenv's default, which getsentry/setup creates."""
    config_path = os.path.join(home, ".config", "sentry-devenv", "config.ini")
    try:
        devenv_config: ConfigParser = read_config(config_path)
    except Exception as e:
        raise Exception(f"Failed to read config: {e}")
    coderoot = devenv_config.get("devenv", "coderoot", fallback="")
    return os.path.expanduser(coderoot or os.path.join(home, "code"))
