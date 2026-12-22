"""Shared schema and time-dependent qualification rules."""

import calendar
import json
from datetime import date
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from ai_skills_engine.parity.versions import release

type Document = dict[str, Any]
ENGINE = Path(__file__).resolve().parents[1]
ROUTE = ("host", "interface", "os", "scope", "mode", "role")


@cache
def _validator(name: str) -> Draft202012Validator:
    """Resolve the named contract offline from the installed engine."""
    schema = json.loads((ENGINE / "manifest/parity.schema.json").read_bytes())
    return Draft202012Validator({"$defs": schema["$defs"], "$ref": f"#/$defs/{name}"})


def validate(value: object, name: str) -> None:
    """Validate a document against one named schema.

    Args:
        value: Parsed document.
        name: Definition in the parity schema.

    Raises:
        ValueError: For the first structural violation.
    """
    if error := next(_validator(name).iter_errors(value), None):
        raise ValueError(f"{name} {error.json_path}: {error.message}")


def deadline(checked: date) -> date:
    """Add six calendar months, clamping to the last day.

    Args:
        checked: Observation date.

    Returns:
        Last acceptable deadline.
    """
    carry, offset = divmod(checked.month + 5, 12)
    year, month = checked.year + carry, offset + 1
    return date(year, month, min(checked.day, calendar.monthrange(year, month)[1]))


def key(cell: Document) -> str:
    """Format the complete identity, including separate policy assessments.

    Args:
        cell: Matrix cell.

    Returns:
        Stable diagnostic key.
    """
    return "/".join(
        [*(cell[k] for k in ROUTE), cell["versions"], cell.get("policy", "unassessed")]
    )


def reasons(
    cell: Document, *, today: date, digest: str, version: str | None
) -> list[str]:
    """Evaluate freshness without baking a clock into the generated files.

    Args:
        cell: Compiled assessment.
        today: Evaluation date.
        digest: Current host adapter digest.
        version: Observed product version, if available.

    Returns:
        Applicable recheck triggers for cells with evidence.
    """
    due = []
    if digest != cell["adapterDigest"]:
        due.append("adapter")
    if cell["evidence"] == "docs":
        return due
    checked = date.fromisoformat(cell["checkedOn"])
    expires = date.fromisoformat(cell["recheckBy"])
    if not checked < expires <= deadline(checked):
        raise ValueError(f"{key(cell)}: invalid recheckBy window")
    if today > expires:
        due.append("expired")
    if (
        version
        and cell["version"]
        and release(version)[:2] != release(cell["version"])[:2]
    ):
        due.append("version")
    return due
