"""Persisted consumer acceptance of a semantic projection loss."""

from dataclasses import dataclass
from typing import Literal

from ai_skills_engine.manifest.record import Record

type SemanticField = Literal["invocation", "activation", "permissions", "scope"]


@dataclass(frozen=True)
class ProjectionAcceptance(Record):
    """Accept that one capability loses one semantic field on projection.

    Strict projection rejects every widening loss (for example a user-only
    workflow becoming model-invocable) unless an entry names that capability
    and field. The install plane records each accepted loss in its receipt.
    """

    capability: str
    field: SemanticField
