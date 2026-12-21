"""One vendor item left undelivered by a path exclusion."""

from dataclasses import dataclass


@dataclass(frozen=True, order=True)
class ExcludedItem:
    """A declared or discovered vendor item that a path exclusion removed.

    Attributes:
        vendor: Consumer vendor alias.
        path: Item path relative to the vendor repository root.
        exclusion: The matching exclusion's path or glob.
        cause: Explicit accidental hazard attestation for security rules.
        identities: Security-removed IDs retained only for selector validation.
        category: Security for unsafe items and their dependents.
        reason: The exclusion's reason.
    """

    vendor: str
    path: str
    exclusion: str
    reason: str
    category: str = "preference"
    cause: str | None = None
    identities: tuple[str, ...] = ()
