"""Rewrite vendor links outside the delivered payload to pinned upstream URLs.

ADR 0012 section 3. One rule for every vendor and both delivery planes: a
relative Markdown link or image whose target is outside the delivered payload
is rewritten to the upstream URL at the pinned commit when the target exists
there. A missing target, or one above the repository root, is left exactly as
upstream wrote it and reported. Destinations with host variables (``${...}``)
are left unchanged and not reported. Nothing here fails a build.

The outcome is a pure function of the Markdown bytes, the pinned tree and the
pin. :func:`classify` is the single place that decides a target; a resolver
for moved targets (#739) plugs in where it returns a missing outcome.
"""

from __future__ import annotations

import posixpath
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum, auto
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit

from markdown_it.token import Token

from ai_skills_engine.artifacts.references import markdown_body, rewrite_markdown
from ai_skills_engine.registry.safe_tree import (
    _COMMONMARK,
    _local_markdown_path,
    iter_markdown_destinations,
)

_GITHUB = "github.com/"
_HOST_VARIABLE = "${"


class LinkKind(StrEnum):
    """Which upstream URL form a rewritten destination uses."""

    BLOB = auto()
    TREE = auto()
    RAW = auto()


class DeadReason(StrEnum):
    """Why a destination outside the payload was left as upstream wrote it."""

    MISSING = auto()
    OUTSIDE_REPOSITORY = "outside-repository"
    NO_PERMALINK = "no-permalink"


@dataclass(frozen=True)
class Upstream:
    """The pinned upstream tree a vendor file was read from.

    Attributes:
        root: Extracted repository tree at the pinned commit.
        origin: Origin locator, for example ``github.com/owner/repo``.
        sha: Pinned commit.
        moved: Optional resolver from a target missing at the pin to where it
            moved, computed only from the pinned commit's history (#739).
    """

    root: Path
    origin: str
    sha: str
    moved: Callable[[str], str | None] | None = None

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


@dataclass(frozen=True)
class LinkOutcome:
    """The decision for one destination outside the payload.

    Attributes:
        original: Destination as the CommonMark parser reports it.
        target: Repository-relative target, or None above the repository root.
        kind: URL form for a rewrite, None when left unchanged.
        result: Rewritten destination, None when left unchanged.
        reason: Why the destination was left unchanged, None when rewritten.
    """

    original: str
    target: str | None
    kind: LinkKind | None = None
    result: str | None = None
    reason: DeadReason | None = None

    @property
    def rewritten(self) -> bool:
        """Whether the destination is replaced by an upstream URL.

        Returns:
            True for a rewrite, False for a reported dead link.
        """
        return self.result is not None


@dataclass(frozen=True)
class FileLinks:
    """Every reported outside-payload destination of one delivered file.

    Attributes:
        file: Path of the delivered file, relative to its capability or plugin.
        source_digest: ``sha256:`` digest of the source bytes before rewriting.
        outcomes: Rewritten and dead destinations, sorted by original.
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
                }
                for item in self.outcomes
                if item.rewritten
            ],
            "dead": [
                {
                    "original": item.original,
                    "target": item.target,
                    "reason": str(item.reason),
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
            The record with outcomes sorted by original destination.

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
            _require_fields(item, {"original", "target", "kind", "result"}, file=file)
            outcomes.append(
                LinkOutcome(
                    original=_text(item["original"], file=file),
                    target=_text(item["target"], file=file),
                    kind=LinkKind(item["kind"]),
                    result=_text(item["result"], file=file),
                )
            )
        for item in dead:
            _require_fields(item, {"original", "target", "reason"}, file=file)
            target = item["target"]
            outcomes.append(
                LinkOutcome(
                    original=_text(item["original"], file=file),
                    target=None if target is None else _text(target, file=file),
                    reason=DeadReason(item["reason"]),
                )
            )
        return cls(
            file=file,
            source_digest=source_digest,
            outcomes=tuple(sorted(outcomes, key=lambda item: item.original)),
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


def _image_sources(text: str) -> frozenset[str]:
    """Collect destinations used as image sources, including reference images.

    Args:
        text: Markdown body.

    Returns:
        Parsed image ``src`` values.
    """

    def walk(tokens: Sequence[Token]) -> Iterator[str]:
        for token in tokens:
            if token.type == "image":
                src = token.attrGet("src")
                if isinstance(src, str) and src:
                    yield src
            if token.children:
                yield from walk(token.children)

    return frozenset(walk(_COMMONMARK.parse(text)))


def _existing(root: Path, relative: str) -> LinkKind | None:
    """Check a repository path exactly, without following any symlink.

    Each component must match a directory entry byte for byte, so the
    outcome does not depend on a case-insensitive host filesystem.

    Args:
        root: Pinned tree.
        relative: Normalized repository-relative POSIX path.

    Returns:
        ``BLOB`` for a file, ``TREE`` for a directory, None otherwise.
    """
    current = root
    for part in () if not relative else relative.split("/"):
        if not current.is_dir() or part not in {
            entry.name for entry in current.iterdir()
        }:
            return None
        current /= part
        if current.is_symlink():
            return None
    if current.is_dir():
        return LinkKind.TREE
    if current.is_file():
        return LinkKind.BLOB
    return None


def classify(
    raw: str, *, source_file: Path, upstream: Upstream, image: bool
) -> LinkOutcome | None:
    """Decide one destination that is not inside the delivered payload.

    Args:
        raw: Parsed destination.
        source_file: The vendor file containing it, inside ``upstream.root``.
        upstream: Pinned tree and coordinates.
        image: Whether the destination is used as an image source.

    Returns:
        The outcome, or None for remote URLs, in-page anchors and host
        variables, which are left unchanged and not reported.

    Raises:
        ValueError: For an unsafe scheme, backslash or NUL byte.
    """
    if host_variable(raw):
        return None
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
    found = _existing(upstream.root, target)
    if found is None and upstream.moved is not None:
        moved = upstream.moved(target)
        if moved is not None and _existing(upstream.root, moved) is LinkKind.BLOB:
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
    return LinkOutcome(original=raw, target=target, kind=kind, result=url)


def rewrite_upstream_links(
    *,
    text: str,
    source_file: Path,
    upstream: Upstream,
    inside: Callable[[str], str | None],
) -> tuple[str, tuple[LinkOutcome, ...]]:
    """Relocate payload links and rewrite the rest to pinned upstream URLs.

    Only destinations a CommonMark reparse proves are changed, so code spans,
    fenced blocks and prose stay byte-for-byte (see ``rewrite_markdown``).
    Outcomes are decided per destination string: one used both as an image
    and as a link resolves to the raw URL, which serves both.

    Args:
        text: Vendor Markdown, frontmatter included.
        source_file: Its path in the pinned tree.
        upstream: Pinned tree and coordinates.
        inside: For a destination inside the payload, its relocated spelling
            (or the destination itself when unchanged); None when outside.

    Returns:
        New text and the outcomes that are present in it, sorted by original.

    Raises:
        ValueError: For an unsafe destination outside the payload.
    """
    body = markdown_body(text)[1]
    images = _image_sources(body)
    outcomes: dict[str, LinkOutcome] = {}
    relocated: dict[str, str] = {}
    for raw in sorted(set(iter_markdown_destinations(text=body))):
        placed = inside(raw)
        if placed is not None:
            relocated[raw] = placed
            continue
        outcome = classify(
            raw, source_file=source_file, upstream=upstream, image=raw in images
        )
        if outcome is not None:
            outcomes[raw] = outcome

    def replace(raw: str) -> str | None:
        if raw in relocated:
            return relocated[raw]
        outcome = outcomes.get(raw)
        return None if outcome is None else outcome.result

    rewritten = rewrite_markdown(text=text, replace=replace)
    final = set(iter_markdown_destinations(text=markdown_body(rewritten)[1]))
    present = tuple(
        outcome
        for _raw, outcome in sorted(outcomes.items())
        if (outcome.result if outcome.rewritten else outcome.original) in final
    )
    return rewritten, present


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
        Records sorted by owner, file, state and original.
    """
    return tuple(
        sorted(
            records,
            key=lambda item: (
                item["owner"],
                item["file"],
                item["state"],
                item["original"],
            ),
        )
    )


def render_link_sections(
    records: Iterable[Mapping[str, Any]], *, level: str = "###"
) -> list[str]:
    """Render "Rewritten links" and "Dead upstream links" with counts and lists.

    Args:
        records: Flattened, sorted link records.
        level: Markdown heading prefix.

    Returns:
        Markdown lines, without a trailing blank line.
    """
    rewritten = [item for item in records if item["state"] == "rewritten"]
    dead = [item for item in records if item["state"] == "dead"]
    lines = [f"{level} Rewritten links", "", f"Count: {len(rewritten)}", ""]
    lines.extend(
        f"- `{item['owner']}` `{item['file']}`: `{item['original']}` → "
        f"{item['result']}"
        for item in rewritten
    )
    if rewritten:
        lines.append("")
    lines.extend([f"{level} Dead upstream links", "", f"Count: {len(dead)}"])
    if dead:
        lines.append("")
    lines.extend(
        f"- `{item['owner']}` `{item['file']}`: `{item['original']}` "
        f"({item['reason']})"
        for item in dead
    )
    return lines
