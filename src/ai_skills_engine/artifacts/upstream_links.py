"""Rewrite vendor links outside the delivered payload to pinned upstream URLs.

ADR 0012 section 3. One rule for every vendor and both delivery planes: a
relative link or image destination in vendor Markdown, including ``<a href>``
and ``<img src>`` in HTML, whose target is outside the delivered payload is
rewritten to the upstream URL at the pinned commit when the target exists
there. A missing target, one above the repository root, a destination using
an allowed extra scheme (``tel:``, ``ftp:``) and a rewrite the parser
cannot prove are left exactly as upstream wrote them and reported.
Safe destinations with host variables (``${...}``) are left unchanged and not
reported. Unapproved schemes, backslashes and NUL bytes fail the build.

The outcome is a pure function of the Markdown bytes, the pinned tree and the
pin. :func:`classify` is the single place that decides a target; a resolver
for moved targets (#739) plugs in through :attr:`Upstream.moved`.
"""

from __future__ import annotations

import hashlib
import posixpath
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum, auto
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit

from ai_skills_engine.artifacts.references import (
    Destination,
    apply_edits,
    destinations,
    markdown_body,
    needs_quotes,
    skipped_html,
)
from ai_skills_engine.registry.safe_tree import (
    _local_markdown_path,
    check_vendor_link,
)

_GITHUB = "github.com/"
_HOST_VARIABLE = "${"
# Report lists show at most this many entries per section, like file deltas.
LINK_CAP = 50


class LinkKind(StrEnum):
    """Where a rewritten destination points."""

    BLOB = auto()
    TREE = auto()
    RAW = auto()
    LOCAL = auto()


class DeadReason(StrEnum):
    """Why a destination outside the payload was left as upstream wrote it."""

    MISSING = auto()
    OUTSIDE_REPOSITORY = "outside-repository"
    NO_PERMALINK = "no-permalink"
    OTHER_SCHEME = "other-scheme"
    UNREWRITABLE = auto()
    SECURITY = "security-excluded"


@dataclass(frozen=True)
class Upstream:
    """The pinned upstream tree a vendor file was read from.

    Attributes:
        root: Extracted repository tree at the pinned commit.
        origin: Origin locator, for example ``github.com/owner/repo``.
        sha: Pinned commit.
        moved: Optional resolver from a target missing at the pin to where it
            moved, computed only from the pinned commit's history (#739).
        blocked: Security-excluded source paths, including dependents.
        cache: Directory listings and target digests read from the tree.
    """

    root: Path
    origin: str
    sha: str
    moved: Callable[[str], str | None] | None = None
    cache: dict[tuple[str, str], Any] = field(
        default_factory=dict, compare=False, repr=False
    )

    blocked: tuple[str, ...] = ()

    def forbidden(self, path: str) -> bool:
        """Check the target against every security-excluded item tree.

        Args:
            path: Normalized source coordinate.

        Returns:
            Whether the destination must stay inert.
        """
        return any(
            not path
            or path == item
            or path.startswith(item + "/")
            or item.startswith(path + "/")
            for item in self.blocked
        )

    def root_target(self, local: str) -> Path | None:
        """Locate a root-relative link without probing outside the pinned tree.

        Args:
            local: Decoded path beginning with a slash.

        Returns:
            Source path, or None for a link above the repository root.
        """
        target = posixpath.normpath(local.lstrip("/"))
        if target == ".." or target.startswith("../"):
            return None
        return self.root / target

    def url(self, *, path: str, kind: LinkKind) -> str | None:
        """Build the permalink of a repository path at the pinned commit.

        Args:
            path: Normalized repository-relative POSIX path; empty for the root.
            kind: URL form.

        Returns:
            Permalink, or None when the origin is not a GitHub repository.
        """
        if not self.origin.startswith(_GITHUB):
            return None
        repository = self.origin.removeprefix(_GITHUB)
        if repository.count("/") != 1 or not all(repository.split("/")):
            return None
        encoded = quote(path, safe="/")
        if kind is LinkKind.RAW:
            return (
                f"https://raw.githubusercontent.com/{repository}/{self.sha}/{encoded}"
            )
        base = f"https://github.com/{repository}/{kind}/{self.sha}"
        return f"{base}/{encoded}" if encoded else base

    def _names(self, directory: str) -> frozenset[str]:
        """List one directory of the tree once.

        Args:
            directory: Repository-relative POSIX directory, empty for the root.

        Returns:
            Entry names, empty when it is not a real directory.
        """
        key = ("names", directory)
        if key not in self.cache:
            path = self.root / directory if directory else self.root
            self.cache[key] = (
                frozenset(entry.name for entry in path.iterdir())
                if path.is_dir() and not path.is_symlink()
                else frozenset()
            )
        names: frozenset[str] = self.cache[key]
        return names

    def existing(self, relative: str) -> LinkKind | None:
        """Check a repository path exactly, without following any symlink.

        Each component must match a directory entry byte for byte, so the
        outcome does not depend on a case-insensitive host filesystem.

        Args:
            relative: Normalized repository-relative POSIX path.

        Returns:
            ``BLOB`` for a file, ``TREE`` for a directory, None otherwise.
        """
        parent = ""
        for part in () if not relative else relative.split("/"):
            if part not in self._names(parent):
                return None
            parent = f"{parent}/{part}" if parent else part
            if (self.root / parent).is_symlink():
                return None
        path = self.root / relative if relative else self.root
        if path.is_dir():
            return LinkKind.TREE
        return LinkKind.BLOB if path.is_file() else None

    def digest(self, relative: str) -> str:
        """Digest a link target's content at the pinned commit.

        A file digests its bytes. A folder digests the sorted paths and byte
        digests of every regular file below it; symlinks are skipped.

        Args:
            relative: Existing repository-relative POSIX path.

        Returns:
            ``sha256:`` digest.
        """
        key = ("digest", relative)
        if key not in self.cache:
            path = self.root / relative if relative else self.root
            if path.is_file():
                value = hashlib.sha256(path.read_bytes()).hexdigest()
            else:
                lines = sorted(
                    f"{item.relative_to(path).as_posix()}\0"
                    f"{hashlib.sha256(item.read_bytes()).hexdigest()}"
                    for item in path.rglob("*")
                    if not item.is_symlink() and item.is_file()
                )
                value = hashlib.sha256("\n".join(lines).encode()).hexdigest()
            self.cache[key] = "sha256:" + value
        digest: str = self.cache[key]
        return digest


@dataclass(frozen=True)
class LinkOutcome:
    """The decision for one reported destination.

    Attributes:
        original: Destination as the parser reports it.
        target: Repository-relative target, or None when there is none.
        kind: URL form for a rewrite, None when left unchanged.
        result: Rewritten destination, None when left unchanged.
        reason: Why the destination was left unchanged, None when rewritten.
        target_digest: Content digest of a rewritten target at the pin.
        cause: Why an ``unrewritable`` destination was left, when known.
    """

    original: str
    target: str | None
    kind: LinkKind | None = None
    result: str | None = None
    reason: DeadReason | None = None
    target_digest: str | None = None
    cause: str | None = None

    @property
    def rewritten(self) -> bool:
        """Whether the destination is relocated locally or replaced by an upstream URL.

        Returns:
            True for a rewrite, False for a destination left as written.
        """
        return self.result is not None

    def unrewritable(self, cause: str | None = None) -> LinkOutcome:
        """Report a destination that is left unchanged though it could not be
        rewritten safely.

        Args:
            cause: Why, when known.

        Returns:
            The same destination and target, left with reason ``unrewritable``.
        """
        return LinkOutcome(
            original=self.original,
            target=self.target,
            reason=DeadReason.UNREWRITABLE,
            cause=cause,
        )

    def order(self) -> tuple[str, str, str, str]:
        """Sort key that is total over outcomes of one file.

        Returns:
            Original, result, reason and cause.
        """
        return (
            self.original,
            self.result or "",
            str(self.reason or ""),
            self.cause or "",
        )


@dataclass(frozen=True)
class FileLinks:
    """Every reported destination of one delivered file.

    Attributes:
        file: Path of the delivered file, relative to its capability or plugin.
        source_digest: ``sha256:`` digest of the source bytes before rewriting.
        outcomes: Rewritten and left destinations, in :meth:`LinkOutcome.order`.
    """

    file: str
    source_digest: str
    outcomes: tuple[LinkOutcome, ...]

    def to_json(self) -> dict[str, Any]:
        """Serialize the record for the artifact index.

        Returns:
            ``file``, ``sourceDigest``, ``rewritten`` and ``dead`` lists.
        """
        return {
            "file": self.file,
            "sourceDigest": self.source_digest,
            "rewritten": [
                {
                    "original": item.original,
                    "target": item.target,
                    "kind": str(item.kind),
                    "result": item.result,
                    "targetDigest": item.target_digest,
                }
                for item in self.outcomes
                if item.rewritten
            ],
            "dead": [
                {
                    "original": item.original,
                    "target": item.target,
                    "reason": str(item.reason),
                    **({} if item.cause is None else {"cause": item.cause}),
                }
                for item in self.outcomes
                if not item.rewritten
            ],
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> FileLinks:
        """Parse a record written by :meth:`to_json`.

        Args:
            data: Serialized record.

        Returns:
            The record with outcomes in :meth:`LinkOutcome.order`.

        Raises:
            TypeError: If the record, an outcome or a field has the wrong type.
            ValueError: If the record or one of its outcomes has missing or
                unknown fields, or an unknown kind or reason.
        """
        _require_fields(data, {"file", "sourceDigest", "rewritten", "dead"})
        file, source_digest = data["file"], data["sourceDigest"]
        rewritten, dead = data["rewritten"], data["dead"]
        if not isinstance(file, str) or not isinstance(source_digest, str):
            raise TypeError("Link record file and sourceDigest must be strings")
        if not isinstance(rewritten, list) or not isinstance(dead, list):
            raise TypeError(f"{file}: link record rewritten and dead must be lists")
        outcomes = []
        for item in rewritten:
            _require_fields(
                item,
                {"original", "target", "kind", "result", "targetDigest"},
                file=file,
            )
            outcomes.append(
                LinkOutcome(
                    original=_text(item["original"], file=file),
                    target=_text(item["target"], file=file),
                    kind=LinkKind(item["kind"]),
                    result=_text(item["result"], file=file),
                    target_digest=_text(item["targetDigest"], file=file),
                )
            )
        for item in dead:
            fields = {"original", "target", "reason"}
            if isinstance(item, Mapping) and "cause" in item:
                fields.add("cause")
            _require_fields(item, fields, file=file)
            target, cause = item["target"], item.get("cause")
            outcomes.append(
                LinkOutcome(
                    original=_text(item["original"], file=file),
                    target=None if target is None else _text(target, file=file),
                    reason=DeadReason(item["reason"]),
                    cause=None if cause is None else _text(cause, file=file),
                )
            )
        return cls(
            file=file,
            source_digest=source_digest,
            outcomes=tuple(sorted(outcomes, key=LinkOutcome.order)),
        )


def _require_fields(data: object, fields: set[str], *, file: str = "") -> None:
    """Require a mapping with exactly ``fields``.

    Args:
        data: Parsed JSON value.
        fields: Expected keys.
        file: File the record describes, for the message.

    Raises:
        TypeError: If ``data`` is not a mapping.
        ValueError: If its keys differ from ``fields``.
    """
    label = file or "link record"
    if not isinstance(data, Mapping):
        raise TypeError(f"{label}: malformed link fields {type(data).__name__}")
    if set(data) != fields:
        raise ValueError(f"{label}: malformed link fields {sorted(data)}")


def _text(value: object, *, file: str) -> str:
    """Require a string field.

    Args:
        value: Parsed JSON value.
        file: File the record describes, for the message.

    Returns:
        The string.

    Raises:
        TypeError: If ``value`` is not a string.
    """
    if not isinstance(value, str):
        raise TypeError(f"{file}: link field must be a string")
    return value


def host_variable(raw: str) -> bool:
    """Detect a destination the host expands at run time.

    Args:
        raw: Parsed (percent-normalized) destination.

    Returns:
        Whether the decoded destination contains ``${``.
    """
    return _HOST_VARIABLE in unquote(raw)


def classify(
    raw: str,
    *,
    source_file: Path,
    upstream: Upstream,
    image: bool,
    relocated: str | None = None,
) -> LinkOutcome | None:
    """Decide one destination that needs a rewrite or a report.

    Args:
        raw: Parsed destination.
        source_file: The vendor file containing it, inside ``upstream.root``.
        upstream: Pinned tree and coordinates.
        image: Whether the destination is used as an image source.
        relocated: Delivered spelling for a local relocation.

    Returns:
        The outcome, or None for remote URLs, in-page anchors and host
        variables, which are left unchanged and not reported.

    Raises:
        ValueError: For an unsafe scheme, backslash or NUL byte.
    """
    report_scheme = check_vendor_link(raw)
    if host_variable(raw):
        return None
    if report_scheme:
        return LinkOutcome(original=raw, target=None, reason=DeadReason.OTHER_SCHEME)
    local = _local_markdown_path(raw_target=raw)
    if local is None:
        return None
    directory = source_file.parent.relative_to(upstream.root).as_posix()
    joined = local.lstrip("/") if local.startswith("/") else f"{directory}/{local}"
    target = posixpath.normpath(joined)
    if target == ".." or target.startswith(("../", "/")):
        return LinkOutcome(
            original=raw, target=None, reason=DeadReason.OUTSIDE_REPOSITORY
        )
    target = "" if target == "." else target
    if upstream.forbidden(target):
        return LinkOutcome(original=raw, target=target, reason=DeadReason.SECURITY)
    if relocated == raw:
        return None
    found = upstream.existing(target)
    if relocated is not None:
        if found is None:
            return LinkOutcome(
                original=raw, target=target, reason=DeadReason.UNREWRITABLE
            )
        return LinkOutcome(
            original=raw,
            target=target,
            kind=LinkKind.LOCAL,
            result=relocated,
            target_digest=upstream.digest(target),
        )
    if found is None and upstream.moved is not None:
        moved = upstream.moved(target)
        if moved is not None and upstream.forbidden(moved):
            return LinkOutcome(original=raw, target=moved, reason=DeadReason.SECURITY)
        if moved is not None and upstream.existing(moved) is LinkKind.BLOB:
            target, found = moved, LinkKind.BLOB
    if found is LinkKind.BLOB and local.endswith("/"):
        found = None  # A file spelled as a folder does not exist upstream.
    if found is None:
        return LinkOutcome(original=raw, target=target, reason=DeadReason.MISSING)
    kind = LinkKind.RAW if image and found is LinkKind.BLOB else found
    url = upstream.url(path=target, kind=kind)
    if url is None:
        return LinkOutcome(original=raw, target=target, reason=DeadReason.NO_PERMALINK)
    parts = urlsplit(raw)
    if parts.query:
        url += "?" + parts.query
    if parts.fragment:
        url += "#" + parts.fragment
    return LinkOutcome(
        original=raw,
        target=target,
        kind=kind,
        result=url,
        target_digest=upstream.digest(target),
    )


def rewrite_upstream_links(
    *,
    text: str,
    source_file: Path,
    upstream: Upstream,
    inside: Callable[[str], str | None],
) -> tuple[str, tuple[LinkOutcome, ...]]:
    """Relocate payload links and rewrite the rest to pinned upstream URLs.

    Destinations are proven by one reparse (:func:`destinations`), so code
    spans, fenced blocks and prose stay byte-for-byte, and every edit is
    applied in one pass. Each occurrence is decided on its own: an image
    gets the raw URL, a link to the same file the ``blob/`` URL. A rewrite
    that cannot be proven is left unchanged and reported as ``unrewritable``.

    Args:
        text: Vendor Markdown, frontmatter included.
        source_file: Its path in the pinned tree.
        upstream: Pinned tree and coordinates.
        inside: For a destination inside the payload, its relocated spelling
            (or the destination itself when unchanged); None when outside.

    Returns:
        New text and every reported outcome, in :meth:`LinkOutcome.order`.

    Raises:
        ValueError: For an unsafe destination outside the payload.
    """
    prefix, body = markdown_body(text)
    proven, unlocated = destinations(body)
    decided: dict[tuple[str, bool], LinkOutcome | None] = {}

    def decide(value: str, *, image: bool) -> LinkOutcome | None:
        if (value, image) not in decided:
            relocated = None if check_vendor_link(value) else inside(value)
            decided[value, image] = (
                None
                if relocated == value and not upstream.blocked
                else classify(
                    value,
                    source_file=source_file,
                    upstream=upstream,
                    image=image,
                    relocated=relocated,
                )
            )
        return decided[value, image]

    edits: list[tuple[Destination, str]] = []
    left: set[LinkOutcome] = set()
    rewrites: dict[Destination, LinkOutcome] = {}
    for destination in proven:
        outcome = decide(destination.value, image=destination.image)
        if outcome is None:
            continue
        if outcome.result is None:
            left.add(outcome)
        else:
            rewrites[destination] = outcome
            edits.append((destination, outcome.result))
    for value in sorted(unlocated):
        outcome = decide(value, image=False)
        if outcome is not None:
            left.add(outcome.unrewritable() if outcome.rewritten else outcome)
    for value, cause in skipped_html(body):
        outcome = decide(value, image=False)
        if outcome is not None:
            left.add(outcome.unrewritable(cause))
    edited, refused = apply_edits(body=body, edits=edits)
    outcomes = left | {
        (
            outcome.unrewritable(_refusal(destination, outcome))
            if edited is None or destination in refused
            else outcome
        )
        for destination, outcome in rewrites.items()
    }
    return prefix + (body if edited is None else edited), tuple(
        sorted(outcomes, key=LinkOutcome.order)
    )


def _refusal(destination: Destination, outcome: LinkOutcome) -> str | None:
    """Name the cause of a refused HTML edit, when it is the quoting rule.

    Args:
        destination: Destination whose edit was refused.
        outcome: Planned rewrite.

    Returns:
        The cause, or None when the edit failed the whole-file check.
    """
    if (
        destination.html
        and outcome.result
        and needs_quotes(destination, outcome.result)
    ):
        return "unquoted HTML value would need quotes"
    return None


def code(text: str) -> str:
    """Render text as one Markdown code span, whatever backticks it contains.

    Args:
        text: Literal text, for example a file name or destination.

    Returns:
        A code span that shows ``text`` verbatim on one line.
    """
    flat = text.replace("\r", " ").replace("\n", " ")
    fence = "`" * (max((len(run) for run in re.findall("`+", flat)), default=0) + 1)
    padded = f" {flat} " if flat.startswith("`") or flat.endswith("`") else flat
    return f"{fence}{padded}{fence}"


def flatten_links(
    owner: str, links: Iterable[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Flatten serialized :class:`FileLinks` records of one owner.

    Args:
        owner: Capability ID or plugin ID that delivers the files.
        links: ``FileLinks.to_json()`` records.

    Returns:
        One record per outcome with ``state``, ``owner`` and ``file``.
    """
    return [
        {"state": state, "owner": owner, "file": item["file"], **link}
        for item in links
        for state in ("rewritten", "dead")
        for link in item[state]
    ]


def link_records(index: Mapping[str, Any]) -> tuple[dict[str, Any], ...]:
    """Flatten the per-capability link records of an artifact index.

    Args:
        index: Catalog or vendor-scoped artifact index.

    Returns:
        One record per outcome, sorted by owner, file and original.
    """
    records = [
        record
        for package in index.get("packages", ())
        for capability in package.get("capabilities", ())
        for record in flatten_links(capability["id"], capability.get("links", ()))
    ]
    return sort_links(records)


def sort_links(records: Iterable[dict[str, Any]]) -> tuple[dict[str, Any], ...]:
    """Order flattened link records deterministically.

    Args:
        records: Flattened records.

    Returns:
        Records sorted by owner, file, state, original and outcome.
    """
    return tuple(
        sorted(
            records,
            key=lambda item: (
                item["owner"],
                item["file"],
                item["state"],
                item["original"],
                item.get("result") or "",
                item.get("reason") or "",
            ),
        )
    )


def _describe(item: Mapping[str, Any]) -> str:
    """Render what one destination became.

    Args:
        item: Flattened link record.

    Returns:
        ``original → result`` for a rewrite, ``original (reason)`` otherwise.
    """
    if item["state"] == "rewritten":
        # Query and fragment text come from the vendor: never render it live.
        return f"{code(item['original'])} → {code(item['result'])}"
    cause = item.get("cause")
    detail = item["reason"] if cause is None else f"{item['reason']}: {cause}"
    return f"{code(item['original'])} ({detail})"


def render_link_sections(
    records: Iterable[Mapping[str, Any]], *, level: str = "###", cap: int = LINK_CAP
) -> list[str]:
    """Render "Rewritten links" and "Dead upstream links" with counts and lists.

    Names are shown as code spans that survive backticks, and each list shows
    at most ``cap`` entries followed by a count of the rest.

    Args:
        records: Flattened, sorted link records.
        level: Markdown heading prefix.
        cap: Maximum entries listed per section.

    Returns:
        Markdown lines, without a trailing blank line.
    """
    items = list(records)
    rewritten = [item for item in items if item["state"] == "rewritten"]
    dead = [item for item in items if item["state"] == "dead"]
    lines: list[str] = []
    for title, chosen in (
        ("Rewritten links", rewritten),
        ("Dead upstream links", dead),
    ):
        if lines:
            lines.append("")
        lines.extend([f"{level} {title}", "", f"Count: {len(chosen)}"])
        if chosen:
            lines.append("")
        lines.extend(
            f"- {code(item['owner'])} {code(item['file'])}: {_describe(item)}"
            for item in chosen[:cap]
        )
        if len(chosen) > cap:
            lines.append(f"- … {len(chosen) - cap} more link(s) omitted (cap {cap})")
    return lines
