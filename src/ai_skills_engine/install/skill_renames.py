"""Recoverable spelling changes for managed skill directories."""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.gateway import DIRECTORIES, unlinked
from ai_skills_engine.paths import RENAME_PREFIX, skill_destination_key


def _directories(paths: Collection[str]) -> dict[tuple[str, str], str]:
    """Index managed skill roots without folding the files inside them."""
    result: dict[tuple[str, str], str] = {}
    for path in paths:
        for host in DIRECTORIES.values():
            if path.startswith(host + "/") and path.endswith("/SKILL.md"):
                name = path[len(host) + 1 : -len("/SKILL.md")]
                if "/" not in name:
                    key = host, skill_destination_key(name)
                    if result.setdefault(key, name) != name:
                        raise InstallError(f"skill destination collision: {path}")
    return result


@dataclass(frozen=True)
class Rename:
    """A journaled two-step rename of one directory on the same volume."""

    source: str
    target: str
    temporary: str
    device: int
    inode: int

    def locate(self, *, partial: bool) -> str:
        """Find the owned directory even if the process died between renames.

        Args:
            partial: Permit any of the three journaled spellings.

        Returns:
            Current home-relative directory path.
        """
        paths = [
            unlinked(Path.home(), name)
            for name in (self.source, self.target, self.temporary)
        ]
        source, target, temporary = paths
        if (
            self.source.rsplit("/", 1)[0] not in DIRECTORIES.values()
            or source.parent != target.parent
            or source.parent != temporary.parent
            or source.name == target.name
            or skill_destination_key(source.name) != skill_destination_key(target.name)
            or not temporary.name.startswith(RENAME_PREFIX)
        ):
            raise InstallError("invalid skill rename journal")
        matches = [
            entry
            for entry in source.parent.iterdir()
            if entry.name == temporary.name
            or skill_destination_key(entry.name) == skill_destination_key(source.name)
        ]
        if len(matches) == 1:
            current = matches[0]
            info = current.lstat()
            if (
                current.name in {p.name for p in paths}
                and (partial or current.name == target.name)
                and (info.st_dev, info.st_ino) == (self.device, self.inode)
                and current.is_dir()
            ):
                return current.relative_to(Path.home()).as_posix()
        raise InstallError(f"changed or unowned destination: {target}")

    def check_files(self, current: str, paths: Collection[str]) -> None:
        """Keep unrelated files and linked descendants out of directory moves.

        Args:
            current: Actual directory spelling, possibly the temporary sibling.
            paths: Permitted paths under the final spelling.
        """
        directory = unlinked(Path.home(), current)
        for child in directory.rglob("*"):
            name = self.target + "/" + child.relative_to(directory).as_posix()
            if (
                child.is_symlink()
                or child.is_junction()
                or (not child.is_dir() and name not in paths)
            ):
                raise InstallError(f"unowned path in managed skill: {child}")

    def move(self, *, reverse: bool) -> None:
        """Move through the journaled sibling, resuming an interrupted reversal.

        Args:
            reverse: Restore the original spelling instead of publishing the new one.
        """
        current = self.locate(partial=True)
        end = self.source if reverse else self.target
        if not reverse and current != self.source:
            raise InstallError(f"destination changed during rename: {current}")
        if current == end:
            return
        home = Path.home()
        if current != self.temporary:
            (home / current).rename(home / self.temporary)
        if (home / end).exists() or (home / end).is_symlink():
            raise InstallError(f"destination changed during rename: {end}")
        (home / self.temporary).rename(home / end)


def plan_renames(
    old: Collection[str], new: Collection[str], touched: Collection[str]
) -> list[Rename]:
    """Match only owned skill roots and refuse distinct, unowned peers.

    Args:
        old: Previous receipt paths.
        new: Following receipt paths.
        touched: Paths selected by this operation.

    Returns:
        Directory moves to include in the pending transaction.
    """
    previous = _directories(old)
    moves = []
    for (host, key), name in _directories(new).items():
        target = f"{host}/{name}"
        if target + "/SKILL.md" not in touched:
            continue
        prior = previous.get((host, key))
        if prior == name:
            continue
        parent = unlinked(Path.home(), host)
        if not parent.is_dir():
            continue
        for entry in parent.iterdir():
            if skill_destination_key(entry.name) == key and entry.name != (
                prior or name
            ):
                raise InstallError(f"unowned destination: move {entry} aside first")
        if prior is None:
            continue
        source = f"{host}/{prior}"
        directory = unlinked(Path.home(), source)
        info = directory.stat()
        moves.append(
            Rename(
                source,
                target,
                f"{host}/{RENAME_PREFIX}{uuid4().hex}",
                info.st_dev,
                info.st_ino,
            )
        )
        moves[-1].check_files(
            source, {relocate(path, {source: target}) for path in old}
        )
    return moves


def relocate(name: str, roots: Mapping[str, str]) -> str:
    """Translate a skill path while preserving its exact internal spelling.

    Args:
        name: Home-relative file path.
        roots: Directory spellings to substitute.

    Returns:
        Path under the corresponding directory, or the unchanged input.
    """
    for root, replacement in roots.items():
        if name.startswith(root + "/"):
            return replacement + name[len(root) :]
    return name
