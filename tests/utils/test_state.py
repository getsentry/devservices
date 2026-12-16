from __future__ import annotations

from devservices.utils.state import ServiceRepo
from devservices.utils.state import ServiceRuntime
from devservices.utils.state import State
from devservices.utils.state import StateTables
from testing.utils import record_service_repo


def test_state_simple() -> None:
    state = State()
    assert state.get_service_entries(StateTables.STARTED_SERVICES) == []


def test_state_update_service_entry() -> None:
    state = State()
    state.update_service_entry(
        "example-service", "default", StateTables.STARTED_SERVICES
    )
    assert state.get_service_entries(StateTables.STARTED_SERVICES) == [
        "example-service"
    ]
    assert state.get_active_modes_for_service(
        "example-service", StateTables.STARTED_SERVICES
    ) == ["default"]


def test_state_remove_service_entry() -> None:
    state = State()
    state.update_service_entry(
        "example-service", "default", StateTables.STARTED_SERVICES
    )
    assert state.get_service_entries(StateTables.STARTED_SERVICES) == [
        "example-service"
    ]
    assert state.get_active_modes_for_service(
        "example-service", StateTables.STARTED_SERVICES
    ) == ["default"]
    state.remove_service_entry("example-service", StateTables.STARTED_SERVICES)
    assert state.get_service_entries(StateTables.STARTED_SERVICES) == []


def test_state_remove_unknown_service() -> None:
    state = State()
    state.remove_service_entry("unknown-service", StateTables.STARTED_SERVICES)
    assert state.get_service_entries(StateTables.STARTED_SERVICES) == []


def test_start_service_twice() -> None:
    state = State()
    state.update_service_entry(
        "example-service", "default", StateTables.STARTED_SERVICES
    )
    assert state.get_service_entries(StateTables.STARTED_SERVICES) == [
        "example-service"
    ]
    assert state.get_active_modes_for_service(
        "example-service", StateTables.STARTED_SERVICES
    ) == ["default"]
    state.update_service_entry(
        "example-service", "default", StateTables.STARTED_SERVICES
    )
    assert state.get_service_entries(StateTables.STARTED_SERVICES) == [
        "example-service"
    ]
    assert state.get_active_modes_for_service(
        "example-service", StateTables.STARTED_SERVICES
    ) == ["default"]


def test_get_mode_for_nonexistent_service() -> None:
    state = State()
    assert (
        state.get_active_modes_for_service(
            "unknown-service", StateTables.STARTED_SERVICES
        )
        == []
    )


def test_get_and_update_service_runtime() -> None:
    state = State()
    state.update_service_runtime("example-service", ServiceRuntime.CONTAINERIZED)
    assert state.get_service_runtime("example-service") == ServiceRuntime.CONTAINERIZED
    state.update_service_runtime("example-service", ServiceRuntime.LOCAL)
    assert state.get_service_runtime("example-service") == ServiceRuntime.LOCAL
    state.update_service_runtime("example-service", ServiceRuntime.CONTAINERIZED)
    assert state.get_service_runtime("example-service") == ServiceRuntime.CONTAINERIZED


def test_get_service_runtime_defaults_to_containerized() -> None:
    state = State()
    assert state.get_service_runtime("unknown-service") == ServiceRuntime.CONTAINERIZED


def test_get_services_by_runtime() -> None:
    state = State()
    assert state.get_services_by_runtime(ServiceRuntime.CONTAINERIZED) == []
    assert state.get_services_by_runtime(ServiceRuntime.LOCAL) == []
    state.update_service_runtime("first-service", ServiceRuntime.CONTAINERIZED)
    state.update_service_runtime("second-service", ServiceRuntime.LOCAL)
    state.update_service_runtime("third-service", ServiceRuntime.CONTAINERIZED)
    assert state.get_services_by_runtime(ServiceRuntime.CONTAINERIZED) == [
        "first-service",
        "third-service",
    ]
    assert state.get_services_by_runtime(ServiceRuntime.LOCAL) == ["second-service"]

    state.update_service_runtime("first-service", ServiceRuntime.LOCAL)
    assert state.get_services_by_runtime(ServiceRuntime.CONTAINERIZED) == [
        "third-service"
    ]
    assert state.get_services_by_runtime(ServiceRuntime.LOCAL) == [
        "second-service",
        "first-service",
    ]


def test_clear_state() -> None:
    state = State()
    state.update_service_entry("first-service", "default", StateTables.STARTED_SERVICES)
    state.update_service_entry(
        "second-service", "default", StateTables.STARTING_SERVICES
    )
    state.update_service_runtime("first-service", ServiceRuntime.CONTAINERIZED)
    state.update_service_runtime("second-service", ServiceRuntime.LOCAL)
    record_service_repo("first-service", "/code/first-service")
    assert state.get_service_entries(StateTables.STARTED_SERVICES) == ["first-service"]
    assert state.get_service_entries(StateTables.STARTING_SERVICES) == [
        "second-service"
    ]
    assert state.get_services_by_runtime(ServiceRuntime.CONTAINERIZED) == [
        "first-service"
    ]
    assert state.get_services_by_runtime(ServiceRuntime.LOCAL) == ["second-service"]
    state.clear_state()
    assert state.get_service_entries(StateTables.STARTED_SERVICES) == []
    assert state.get_service_entries(StateTables.STARTING_SERVICES) == []
    assert state.get_services_by_runtime(ServiceRuntime.CONTAINERIZED) == []
    assert state.get_services_by_runtime(ServiceRuntime.LOCAL) == []
    assert state.get_service_repos() == {}


def test_service_repo() -> None:
    state = State()
    new = ServiceRepo(repo_path="/code/new", config_path="/code/new/custom.yml")
    assert state.get_service_repo("example-service") is None
    state.update_service_repo("example-service", "/code/old", "/code/old/c.yml")
    state.update_service_repo("Example-Service", new.repo_path, new.config_path)
    assert state.get_service_repo("example-service") == new
    assert state.get_service_repos() == {"Example-Service": new}
    state.update_service_entry(
        "example-service", "default", StateTables.STARTED_SERVICES
    )
    state.remove_service_entry("example-service", StateTables.STARTED_SERVICES)
    assert state.get_service_repo("example-service") == new
    state.remove_stale_service_entry("example-service")
    assert state.get_service_repo("example-service") is None
