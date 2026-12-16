from __future__ import annotations

import json
from pathlib import Path

import pytest

from devservices.commands.list_dependencies import DependencyList
from devservices.commands.list_dependencies import DependencyListing
from devservices.commands.list_services import ServiceList
from devservices.commands.list_services import ServiceListing
from devservices.commands.status import ContainerStatus
from devservices.commands.status import PortMapping
from devservices.commands.status import ProcessStatus
from devservices.commands.status import ServiceStatus

README = Path(__file__).parent.parent / "README.md"


def readme_json_example(heading: str) -> object:
    """Return the first JSON block under a README heading."""
    section = README.read_text().split(f"### {heading}\n", 1)[1]
    block = section.split("```json\n", 1)[1].split("\n```", 1)[0]
    return json.loads(block)


def object_key_sets(value: object) -> set[frozenset[object]]:
    """Return the key set of every JSON object in value."""
    key_sets: set[frozenset[object]] = set()
    if isinstance(value, dict):
        key_sets.add(frozenset(value))
        children: list[object] = list(value.values())
    elif isinstance(value, list):
        children = list(value)
    else:
        children = []
    for item in children:
        key_sets |= object_key_sets(item)
    return key_sets


@pytest.mark.parametrize(
    ("heading", "document_types"),
    [
        (
            "`devservices status --json`",
            (ServiceStatus, ContainerStatus, ProcessStatus, PortMapping),
        ),
        ("`devservices list-services --json`", (ServiceList, ServiceListing)),
        (
            "`devservices list-dependencies --json`",
            (DependencyList, DependencyListing),
        ),
    ],
)
def test_readme_json_examples_match_output_types(
    heading: str, document_types: tuple[type, ...]
) -> None:
    assert object_key_sets(readme_json_example(heading)) == {
        frozenset(document_type.__annotations__) for document_type in document_types
    }
