#!/usr/bin/env python3
"""Check one native build or the complete set of assembled release payloads."""

import argparse
import json
import tarfile
from pathlib import Path

BUDGETS = Path(__file__).with_name("payload_budgets.json")
MAX_BYTES = 100_000_000


def _count_files(path: Path) -> int:
    """Count regular files and reject links, bytecode and empty payloads."""
    count = 0
    with tarfile.open(path, "r:gz") as archive:
        for item in archive:
            if item.isdir():
                continue
            if not item.isfile() or item.name.endswith(".pyc"):
                raise ValueError(f"{path.name}: unexpected member {item.name}")
            count += 1
    if not count:
        raise ValueError(f"{path.name}: no files")
    return count


def check(path: Path, *, native: bool) -> bool:
    """Report measured values and enforce both limits for every expected target.

    Args:
        path: A native archive or the assembled release directory.
        native: Check only the supplied native archive.

    Returns:
        Whether all payloads fit within their budgets.

    Raises:
        ValueError: If any target is missing or unknown.
    """
    budgets = json.loads(BUDGETS.read_bytes())
    expected = {f"ai-skills-{target}.tgz": target for target in budgets}
    archives = [path] if native else sorted(path.glob("ai-skills-*.tgz"))
    found = {archive.name for archive in archives}
    if (
        not found
        or found - expected.keys()
        or (not native and found != expected.keys())
    ):
        raise ValueError(
            f"unexpected or missing payloads: {sorted(found ^ expected.keys())}"
        )
    print(
        f"{'Target':<15} {'Bytes':>12} {'Limit':>12} {'Files':>8} {'Limit':>8}  Result"
    )
    passed = True
    for archive in archives:
        target = expected[archive.name]
        limit = budgets[target]
        size = archive.stat().st_size
        count = _count_files(archive)
        byte_limit = min(limit["bytes"], MAX_BYTES - 1)
        file_limit = limit["files"]
        fits = size <= byte_limit and count <= file_limit
        print(
            f"{target:<15} {size:>12} {byte_limit:>12} {count:>8} {file_limit:>8}  "
            f"{'PASS' if fits else 'FAIL'}"
        )
        passed &= fits
    return passed


def main() -> None:
    """Fail the build on any excess or an unreadable release inventory."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--native", action="store_true", help="check one .tgz")
    args = parser.parse_args()
    try:
        if not check(args.path, native=args.native):
            raise SystemExit("Native payload budget exceeded")
    except (OSError, ValueError, tarfile.TarError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
