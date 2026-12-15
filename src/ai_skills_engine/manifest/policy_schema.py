"""Offline validators for the standalone and embedded policy documents."""

import json
from functools import cache

# nosemgrep: python37-compatibility-importlib2 - the engine requires Python 3.13
from importlib import resources
from typing import Any

from jsonschema import Draft202012Validator
from referencing import Registry, Resource


@cache
def policy_schema() -> dict[str, Any]:
    """Read the published policy schema from the installed package."""
    path = resources.files(__package__).joinpath("policy.v1.schema.json")
    return dict(json.loads(path.read_text(encoding="utf-8")))


@cache
def policy_registry() -> Registry[Any]:
    """Resolve manifest references to the local policy resource offline."""
    schema = policy_schema()
    registry: Registry[Any] = Registry().with_resource(
        schema["$id"], Resource.from_contents(schema)
    )
    return registry


@cache
def policy_validator(*, repo: bool) -> Draft202012Validator:
    """Select the schema for a repository block or standalone document.

    Args:
        repo: Allow repository-specific declarations and legacy spellings.

    Returns:
        The closed validator for this policy source.
    """
    if not repo:
        return Draft202012Validator(policy_schema())
    path = resources.files(__package__).joinpath("ai-skills.v1.schema.json")
    schema = json.loads(path.read_text(encoding="utf-8"))
    return Draft202012Validator(
        {key: schema[key] for key in ("$id", "$schema", "$defs")}
        | {"$ref": "#/$defs/policy"},
        registry=policy_registry(),
    )
