"""Validate, generate or list due host parity cells."""

import argparse
import difflib
import json
import sys
from datetime import date
from pathlib import Path

from ai_skills_engine.atomic_write import atomic_write
from ai_skills_engine.parity.build import compile_matrix
from ai_skills_engine.parity.contract import key, reasons, validate
from ai_skills_engine.paths import resolve_repo_root
from ai_skills_engine.registry.registry import load_unique_yaml_text

_OUTPUTS = ("npm/ai-skills/data/parity.json", "src/ai_skills_engine/data/parity.json")


def _versions(paths: list[Path]) -> dict[tuple[str, str, str], str]:
    """Use only the observed product release from submitted reports."""
    versions: dict[tuple[str, str, str], str] = {}
    for path in paths:
        records = load_unique_yaml_text(
            text=path.read_text(encoding="utf-8"), source=str(path)
        )
        validate(records, "report")
        if not isinstance(records, list):
            raise TypeError("expected doctor report")
        for record in records:
            identity = (record["host"], record["interface"], record["os"])
            if versions.setdefault(identity, record["version"]) != record["version"]:
                raise ValueError(f"conflicting versions for {identity}")
    return versions


def _generate(root: Path, text: str, *, check: bool) -> int:
    """Compare or publish the same bytes for both offline consumers."""
    drift = False
    for name in _OUTPUTS:
        path = root / name
        if not check:
            atomic_write(path=path, data=text.encode())
            continue
        actual = path.read_text(encoding="utf-8") if path.is_file() else ""
        if actual != text:
            drift = True
            sys.stderr.writelines(
                difflib.unified_diff(
                    actual.splitlines(True),
                    text.splitlines(True),
                    fromfile=name,
                    tofile="generated",
                )
            )
    return int(drift)


def main(argv: list[str] | None = None, *, today: date | None = None) -> int:
    """Process author commands without using host CLIs or modifying evidence.

    Args:
        argv: CLI options.
        today: Optional evaluation date for deterministic tests.

    Returns:
        Nonzero for invalid inputs, required failures or generated drift.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["validate", "generate", "due"])
    parser.add_argument("--repo-root", type=Path)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--report", type=Path, action="append", default=[])
    args = parser.parse_args(argv)
    root = resolve_repo_root(override=args.repo_root, parser=parser)
    if args.check and args.command != "generate":
        parser.error("--check requires generate")
    try:
        matrix = compile_matrix(root)
        versions = _versions(args.report)
        failed = False
        for cell in matrix["cells"]:
            due = reasons(
                cell,
                today=today or date.today(),
                digest=matrix["adapterDigests"][cell["host"]],
                version=versions.get((cell["host"], cell["interface"], cell["os"])),
            )
            if args.command == "due":
                if due:
                    print(key(cell), ",".join(due), sep="\t")
            elif cell["required"] and (
                "expired" in due or cell["state"] == "adapter-missing"
            ):
                print(
                    f"{key(cell)}: required cell {','.join(due) or cell['state']}",
                    file=sys.stderr,
                )
                failed = True
        if failed:
            return 1
        if args.command == "generate":
            return _generate(
                root,
                json.dumps(matrix, indent=2, sort_keys=True) + "\n",
                check=args.check,
            )
    except (TypeError, ValueError, OSError) as exc:
        print(f"parity: {exc}", file=sys.stderr)
        return 1
    return 0
