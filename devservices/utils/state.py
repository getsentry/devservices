from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from enum import Enum
from enum import StrEnum
from typing import Literal

from devservices.configs.service_config import default_config_path
from devservices.constants import DEVSERVICES_LOCAL_DIR
from devservices.constants import STATE_DB_FILE
from devservices.utils.legacy_coderoot import find_repos_in_devenv_coderoot

# Version 1 adds service_repos. Stored in SQLite's user_version.
SCHEMA_VERSION = 1


class ServiceRuntime(StrEnum):
    LOCAL = "local"
    CONTAINERIZED = "containerized"


class ServiceState(StrEnum):
    """Whether devservices has started a service standalone."""

    STARTING = "starting"
    STARTED = "started"
    STOPPED = "stopped"


class StateTables(Enum):
    STARTED_SERVICES = "started_services"
    STARTING_SERVICES = "starting_services"
    SERVICE_RUNTIME = "service_runtime"
    SERVICE_REPOS = "service_repos"


@dataclass(frozen=True)
class ServiceRepo:
    """Where a service was last started or toggled from."""

    repo_path: str
    config_path: str


class State:
    _instance: State | None = None
    state_db_file: str
    conn: sqlite3.Connection

    def __new__(cls) -> State:
        if cls._instance is None:
            cls._instance = super(State, cls).__new__(cls)
            if not os.path.exists(DEVSERVICES_LOCAL_DIR):
                os.makedirs(DEVSERVICES_LOCAL_DIR)
            cls._instance.state_db_file = STATE_DB_FILE
            cls._instance.conn = sqlite3.connect(cls._instance.state_db_file)
            cls._instance.initialize_database()
        return cls._instance

    def initialize_database(self) -> None:
        cursor = self.conn.cursor()
        # Formatted strings here and throughout the file should be extremely low risk given these are constants
        cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {StateTables.STARTED_SERVICES.value} (
                service_name TEXT PRIMARY KEY,
                mode TEXT,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """
        )

        cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {StateTables.STARTING_SERVICES.value} (
                service_name TEXT PRIMARY KEY,
                mode TEXT,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """
        )

        cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {StateTables.SERVICE_RUNTIME.value} (
                service_name TEXT PRIMARY KEY,
                runtime TEXT
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """
        )

        # The repository and config file each service was last started or
        # toggled from. It outlives the service's started and runtime rows, so
        # commands can name the service from anywhere.
        cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {StateTables.SERVICE_REPOS.value} (
                service_name TEXT PRIMARY KEY COLLATE NOCASE,
                repo_path TEXT NOT NULL,
                config_path TEXT NOT NULL
            )
        """
        )
        (schema_version,) = cursor.execute("PRAGMA user_version").fetchone()
        if schema_version < SCHEMA_VERSION:
            self._backfill_service_repos()
            cursor.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        self.conn.commit()

    def _backfill_service_repos(self) -> None:
        # Legacy: rows from before schema version 1 have no recorded
        # repository. Record the ones that devenv's coderoot still has.
        cursor = self.conn.cursor()
        cursor.execute(
            f"""
            SELECT service_name FROM {StateTables.STARTED_SERVICES.value}
            UNION SELECT service_name FROM {StateTables.STARTING_SERVICES.value}
            UNION SELECT service_name FROM {StateTables.SERVICE_RUNTIME.value}
            EXCEPT SELECT service_name FROM {StateTables.SERVICE_REPOS.value}
        """
        )
        names = [str(row[0]) for row in cursor.fetchall()]
        if not names:
            return
        for service_name, repo_path in find_repos_in_devenv_coderoot(names).items():
            cursor.execute(
                f"""
                INSERT INTO {StateTables.SERVICE_REPOS.value} (service_name, repo_path, config_path) VALUES (?, ?, ?)
            """,
                (service_name, repo_path, default_config_path(repo_path)),
            )

    def update_service_entry(
        self,
        service_name: str,
        mode: str,
        table: (
            Literal[StateTables.STARTED_SERVICES]
            | Literal[StateTables.STARTING_SERVICES]
        ),
    ) -> None:
        cursor = self.conn.cursor()
        service_entries = self.get_service_entries(table)
        active_modes = self.get_active_modes_for_service(service_name, table)
        if service_name in service_entries and mode in active_modes:
            return
        if service_name in service_entries:
            cursor.execute(
                f"""
                UPDATE {table.value} SET mode = ? WHERE service_name = ?
            """,
                (",".join(active_modes + [mode]), service_name),
            )
        else:
            cursor.execute(
                f"""
                INSERT INTO {table.value} (service_name, mode) VALUES (?, ?)
            """,
                (service_name, ",".join(active_modes + [mode])),
            )
        self.conn.commit()

    def remove_service_entry(self, service_name: str, table: StateTables) -> None:
        cursor = self.conn.cursor()
        cursor.execute(
            f"""
            DELETE FROM {table.value} WHERE service_name = ?
        """,
            (service_name,),
        )
        self.conn.commit()

    def get_service_entries(self, table: StateTables) -> list[str]:
        cursor = self.conn.cursor()
        cursor.execute(
            f"""
            SELECT service_name FROM {table.value}
        """
        )
        return [row[0] for row in cursor.fetchall()]

    def get_active_modes_for_service(
        self,
        service_name: str,
        table: (
            Literal[StateTables.STARTED_SERVICES]
            | Literal[StateTables.STARTING_SERVICES]
        ),
    ) -> list[str]:
        cursor = self.conn.cursor()
        cursor.execute(
            f"""
            SELECT mode FROM {table.value} WHERE service_name = ?
        """,
            (service_name,),
        )
        result = cursor.fetchone()
        if result is None:
            return []
        return str(result[0]).split(",")

    def get_service_runtime(self, service_name: str) -> ServiceRuntime:
        cursor = self.conn.cursor()
        cursor.execute(
            f"""
            SELECT runtime FROM {StateTables.SERVICE_RUNTIME.value} WHERE service_name = ?
        """,
            (service_name,),
        )
        result = cursor.fetchone()
        if result is None:
            return ServiceRuntime.CONTAINERIZED
        return ServiceRuntime(result[0])

    def update_service_runtime(
        self, service_name: str, runtime: ServiceRuntime
    ) -> None:
        cursor = self.conn.cursor()
        cursor.execute(
            f"""
            INSERT OR REPLACE INTO {StateTables.SERVICE_RUNTIME.value} (service_name, runtime) VALUES (?, ?)
        """,
            (service_name, runtime),
        )
        self.conn.commit()

    def get_services_by_runtime(self, runtime: ServiceRuntime) -> list[str]:
        cursor = self.conn.cursor()
        cursor.execute(
            f"""
            SELECT service_name FROM {StateTables.SERVICE_RUNTIME.value} WHERE runtime = ?
        """,
            (runtime,),
        )
        return [row[0] for row in cursor.fetchall()]

    def get_service_repo(self, service_name: str) -> ServiceRepo | None:
        """Return where a service was recorded, matching its name case-insensitively."""
        cursor = self.conn.cursor()
        cursor.execute(
            f"""
            SELECT repo_path, config_path FROM {StateTables.SERVICE_REPOS.value}
            WHERE service_name = ?
        """,
            (service_name,),
        )
        result = cursor.fetchone()
        if result is None:
            return None
        return ServiceRepo(repo_path=str(result[0]), config_path=str(result[1]))

    def get_service_repos(self) -> dict[str, ServiceRepo]:
        """Return where each recorded service was recorded, by service name."""
        cursor = self.conn.cursor()
        cursor.execute(
            f"""
            SELECT service_name, repo_path, config_path FROM {StateTables.SERVICE_REPOS.value}
        """
        )
        return {
            str(row[0]): ServiceRepo(repo_path=str(row[1]), config_path=str(row[2]))
            for row in cursor.fetchall()
        }

    def update_service_repo(
        self, service_name: str, repo_path: str, config_path: str
    ) -> None:
        """Record the repository and config file a service runs from."""
        cursor = self.conn.cursor()
        cursor.execute(
            f"""
            INSERT OR REPLACE INTO {StateTables.SERVICE_REPOS.value} (service_name, repo_path, config_path) VALUES (?, ?, ?)
        """,
            (service_name, repo_path, config_path),
        )
        self.conn.commit()

    def remove_stale_service_entry(self, service_name: str) -> None:
        """Remove a service from all state tables.

        Used to clean up entries for services that no longer exist on disk.
        """
        self.remove_service_entry(service_name, StateTables.STARTING_SERVICES)
        self.remove_service_entry(service_name, StateTables.STARTED_SERVICES)
        cursor = self.conn.cursor()
        cursor.execute(
            f"""
            DELETE FROM {StateTables.SERVICE_RUNTIME.value} WHERE service_name = ?
        """,
            (service_name,),
        )
        self.remove_service_entry(service_name, StateTables.SERVICE_REPOS)
        self.conn.commit()

    def clear_state(self) -> None:
        cursor = self.conn.cursor()
        cursor.execute(
            f"""
            DELETE FROM {StateTables.STARTED_SERVICES.value}
        """
        )
        cursor.execute(
            f"""
            DELETE FROM {StateTables.STARTING_SERVICES.value}
        """
        )
        cursor.execute(
            f"""
            DELETE FROM {StateTables.SERVICE_RUNTIME.value}
        """
        )
        cursor.execute(
            f"""
            DELETE FROM {StateTables.SERVICE_REPOS.value}
        """
        )
        self.conn.commit()
