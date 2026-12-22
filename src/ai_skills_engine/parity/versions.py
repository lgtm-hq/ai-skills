"""Numeric host releases and intersections of comparator ranges."""

import re
from dataclasses import dataclass

type Release = tuple[int, int, int]
_RELEASE = re.compile(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:[-+][\w.-]+)?")


def release(value: str) -> Release:
    """Parse a release, keeping build labels out of the numeric comparison.

    Args:
        value: Version or comparator operand.

    Returns:
        Major, minor and patch.

    Raises:
        ValueError: If the release is malformed.
    """
    match = _RELEASE.fullmatch(value)
    if not match:
        raise ValueError(f"invalid version: {value}")
    return int(match[1]), int(match[2] or 0), int(match[3] or 0)


@dataclass(frozen=True)
class Interval:
    """A half-open range of integer release triples."""

    start: Release
    stop: Release | None

    def overlaps(self, other: "Interval") -> bool:
        """Check whether the two ranges share any release.

        Args:
            other: Second range.

        Returns:
            True for a nonempty intersection.
        """
        return (self.stop is None or other.start < self.stop) and (
            other.stop is None or self.start < other.stop
        )


def interval(expression: str) -> Interval:
    """Intersect space-separated comparisons, exact versions or a wildcard.

    Args:
        expression: Matrix version selector.

    Returns:
        Nonempty release range.

    Raises:
        ValueError: For an empty or malformed selector.
    """
    start = (0, 0, 0)
    stop = None
    if expression == "*":
        return Interval(start, stop)
    for term in expression.split():
        operator = term[: len(term) - len(term.lstrip("<=>"))]
        if operator not in ("", "=", ">", "<", ">=", "<="):
            raise ValueError(f"invalid version comparator: {term}")
        value = release(term[len(operator) :])
        following = (value[0], value[1], value[2] + 1)
        if not operator.startswith("<"):
            start = max(start, following if operator == ">" else value)
        if not operator.startswith(">"):
            limit = value if operator == "<" else following
            stop = min(stop, limit) if stop else limit
    if not expression.strip() or (stop and start >= stop):
        raise ValueError(f"empty version range: {expression}")
    return Interval(start, stop)
