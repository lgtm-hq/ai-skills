"""Read selected files from verified bytes without extracting archive paths."""

import hashlib
import io
import ntpath
import tarfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from ai_skills_engine.install.artifact_index import artifact_name
from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.verify import VerifiedPackage
from ai_skills_engine.trust.frontmatter import document_surface


def _check_frontmatter(*, key: str, data: bytes, record: dict[str, Any]) -> None:
    """Refuse a skill whose delivered frontmatter differs from its trust record.

    Args:
        key: Capability ID.
        data: Delivered ``SKILL.md`` bytes.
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
    if (
        any(
            part in ("", ".", "..")
            or part.endswith((" ", "."))
            or part.casefold() == ".git"
            or ntpath.isreserved(part)
            for part in name.split("/")
        )
        or "\\" in name
        or ":" in name
    ):
        raise InstallError(f"unsafe payload path: {name}")
    return name


def skills(
    directory: Path, package: VerifiedPackage, kept: frozenset[str]
) -> Iterator[tuple[str, str, bytes, int]]:
    """Project complete kept skill trees including their embedded resources.

    Args:
        directory: Local catalog directory.
        package: Verified root and embedded index.
        kept: Filtered capability IDs.

    Yields:
        Capability ID, relative path, exact bytes and canonical file mode.

    Raises:
        InstallError: For changed bytes, unsupported roles or unsafe trees.
    """
    data = (directory / artifact_name(package.id)).read_bytes()
    if "sha256:" + hashlib.sha256(data).hexdigest() != package.digest:
        raise InstallError(f"{package.id}: artifact changed after verification")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        members = archive.getmembers()
        for record in package.index["packages"]:
            for item in record["capabilities"]:
                key = item["id"]
                if key not in kept:
                    continue
                if item["role"] != "skill" or item["executionSurface"]:
                    raise InstallError(f"unsupported projection: {key}")
                prefix = checked_path(item["path"]) + "/"
                name = checked_path(key.rsplit("/", 1)[1])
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
