"""Read selected files from verified bytes without extracting archive paths."""

import hashlib
import io
import tarfile
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from ai_skills_engine.install.artifact_index import artifact_name
from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.verify import VerifiedPackage
from ai_skills_engine.paths import (
    safe_segment,
    skill_destination_key,
    valid_skill_names,
)
from ai_skills_engine.trust.frontmatter import document_surface


def _check_frontmatter(*, key: str, data: bytes, record: dict[str, Any]) -> None:
    """Refuse a document whose delivered frontmatter differs from its trust record.

    Args:
        key: Capability ID.
        data: Delivered ``SKILL.md`` or agent document bytes.
        record: Index record the filter evaluated.

    Raises:
        InstallError: For malformed frontmatter or an unrecorded surface.
    """
    try:
        surface = document_surface(text=data.decode("utf-8"))
    except ValueError as error:
        raise InstallError(f"policy-blocked: {key}: {error}") from error
    if surface != record.get("execSurface"):
        raise InstallError(f"policy-blocked: {key} frontmatter surface mismatch")


def checked_path(name: str) -> str:
    """Reject paths with platform-dependent traversal or device semantics.

    Args:
        name: POSIX relative path.

    Returns:
        Original path after validation.

    Raises:
        InstallError: For absolute, ambiguous or unsafe paths.
    """
    if not all(safe_segment(part) for part in name.split("/")):
        raise InstallError(f"unsafe payload path: {name}")
    return name


def _archive(directory: Path, package: VerifiedPackage) -> tarfile.TarFile:
    """Open a package archive after re-checking its verified digest.

    Args:
        directory: Local catalog directory.
        package: Verified root and embedded index.

    Returns:
        Open archive over the verified bytes.

    Raises:
        InstallError: For bytes changed after verification.
    """
    data = (directory / artifact_name(package.id)).read_bytes()
    if "sha256:" + hashlib.sha256(data).hexdigest() != package.digest:
        raise InstallError(f"{package.id}: artifact changed after verification")
    return tarfile.open(fileobj=io.BytesIO(data), mode="r:")


def role_documents(
    directory: Path, package: VerifiedPackage, kept: frozenset[str], *, role: str
) -> Iterator[tuple[str, dict[str, Any], str]]:
    """Read each kept single-document capability of one role.

    Args:
        directory: Local catalog directory.
        package: Verified root and embedded index.
        kept: Filtered capability IDs.
        role: Role to read, such as ``specialist``.

    Yields:
        Capability ID, its index record and its document text.

    Raises:
        InstallError: For changed bytes, unsafe or missing documents, or a
            frontmatter surface that differs from the trust record.
    """
    with _archive(directory, package) as archive:
        members = archive.getmembers()
        for record in package.index["packages"]:
            for item in record["capabilities"]:
                key = item["id"]
                if key not in kept or item["role"] != role:
                    continue
                # The builder keeps the source basename, which may differ from
                # the ID: take the one Markdown entry directly under the root.
                prefix = checked_path(item["path"]) + "/"
                found = [
                    member
                    for member in members
                    if member.name.startswith(prefix)
                    and member.name.endswith(".md")
                    and "/" not in member.name[len(prefix) :]
                ]
                if len(found) != 1 or not found[0].isfile():
                    raise InstallError(f"missing or ambiguous document for {key}")
                name = prefix + checked_path(found[0].name[len(prefix) :])
                stream = archive.extractfile(found[0])
                if stream is None:
                    raise InstallError(f"unreadable payload: {name}")
                data = stream.read()
                _check_frontmatter(key=key, data=data, record=item)
                yield key, item, data.decode("utf-8")


def skill_destinations(
    records: Iterable[Mapping[str, Any]],
) -> dict[str, str]:
    """Resolve kept skill directories before projecting any files.

    Args:
        records: Kept capabilities across the selected packages.

    Returns:
        Original destination spelling by skill ID.

    Raises:
        InstallError: For unsafe, ambiguous or colliding skill destinations.
    """
    owners: dict[str, str] = {}
    destinations: dict[str, str] = {}
    for item in records:
        if item["role"] != "skill":
            continue
        key = item["id"]
        names = item.get("names", [key.rsplit("/", 1)[1]])
        if not valid_skill_names(names):
            raise InstallError(f"invalid skill destination for {key}")
        name = names[0]
        owner = owners.setdefault(skill_destination_key(name), key)
        if owner != key:
            raise InstallError(
                f"skill destination collision: {owner} and {key} ({name})"
            )
        destinations[key] = name
    return destinations


def skills(
    directory: Path, package: VerifiedPackage, kept: frozenset[str]
) -> Iterator[tuple[str, str, bytes, int]]:
    """Project complete kept skill trees including their embedded resources.

    Other roles are projected by :mod:`ai_skills_engine.install.projection`.

    Args:
        directory: Local catalog directory.
        package: Verified root and embedded index.
        kept: Filtered capability IDs.

    Yields:
        Capability ID, relative path, exact bytes and canonical file mode.

    Raises:
        InstallError: For changed bytes, executable skills or unsafe trees.
    """
    destinations = skill_destinations(
        item
        for record in package.index["packages"]
        for item in record["capabilities"]
        if item["id"] in kept
    )
    with _archive(directory, package) as archive:
        members = archive.getmembers()
        for record in package.index["packages"]:
            for item in record["capabilities"]:
                key = item["id"]
                if key not in kept or item["role"] != "skill":
                    continue
                if item["executionSurface"]:
                    raise InstallError(f"unsupported projection: {key}")
                prefix = checked_path(item["path"]) + "/"
                name = destinations[key]
                seen = set()
                for member in members:
                    if not member.name.startswith(prefix) or member.isdir():
                        continue
                    relative = checked_path(member.name[len(prefix) :])
                    if not member.isfile() or relative in seen:
                        raise InstallError(
                            f"unsafe or duplicate payload: {member.name}"
                        )
                    stream = archive.extractfile(member)
                    if stream is None:
                        raise InstallError(f"unreadable payload: {member.name}")
                    seen.add(relative)
                    mode = 0o755 if member.mode & 0o100 else 0o644
                    data = stream.read()
                    if relative == "SKILL.md":
                        _check_frontmatter(key=key, data=data, record=item)
                    yield key, f"{name}/{relative}", data, mode
                if "SKILL.md" not in seen:
                    raise InstallError(f"missing SKILL.md for {key}")


def executable_files(
    directory: Path, package: VerifiedPackage, kept: frozenset[str]
) -> Iterator[tuple[dict[str, Any], dict[str, tuple[bytes, int]]]]:
    """Read selected executable trees from the digest-verified archive."""
    from ai_skills_engine.trust.surface import EXECUTABLE

    items = [
        item
        for record in package.index["packages"]
        for item in record["capabilities"]
        if item["role"] in EXECUTABLE and item["id"] in kept
    ]
    if not items:
        return
    with _archive(directory, package) as archive:
        members = archive.getmembers()
        for item in items:
            prefix = checked_path(item["path"]) + "/"
            files = {}
            for member in members:
                if member.name.startswith(prefix) and not member.isdir():
                    name = checked_path(member.name[len(prefix) :])
                    if not member.isfile() or name in files:
                        raise InstallError(f"unsafe or duplicate payload: {name}")
                    stream = archive.extractfile(member)
                    if stream is None:
                        raise InstallError(f"missing payload: {name}")
                    files[name] = (
                        stream.read(),
                        0o755 if member.mode & 0o100 else 0o644,
                    )
            yield item, files
