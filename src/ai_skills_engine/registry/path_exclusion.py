"""One consumer-owned vendor path exclusion and its reason."""

from dataclasses import dataclass

from ai_skills_engine.manifest.record import Record


@dataclass(frozen=True)
class PathExclusion(Record):
    """Leave every vendor item at or below a file, directory or glob undelivered.

    Attributes:
        path: Exact file, directory (its whole tree) or glob, relative to the
            vendor repository root.
        cause: Explicit accidental hazard attestation for security rules.
        category: Security for unsafe items, absent for preferences.
        reason: Why the items are not delivered; shown in coverage reports and
            never part of a digest.
    """

    path: str
    reason: str
    category: str | None = None
    cause: str | None = None
