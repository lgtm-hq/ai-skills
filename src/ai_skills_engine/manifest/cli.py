"""Author manifest validate/migrate/legacy command entry points."""

import argparse
from collections.abc import Callable
from pathlib import Path

from ai_skills_engine.inventory.cli import vendor_roots
from ai_skills_engine.manifest.legacy import write_legacy
from ai_skills_engine.manifest.load import read_document
from ai_skills_engine.manifest.migrate import migrate
from ai_skills_engine.manifest.terminology import lint_terminology
from ai_skills_engine.manifest.validate import validate_inventory
from ai_skills_engine.paths import resolve_repo_root


def _run(
    argv: list[str] | None,
    *,
    action: str,
    operation: Callable[[Path, argparse.Namespace], int],
) -> int:
    """Parse common root arguments and translate declaration errors to exit 1.

    Args:
        argv: Remaining command arguments.
        action: Manifest subcommand.
        operation: Selected author operation.

    Returns:
        Operation's exit status.
    """
    parser = argparse.ArgumentParser(description=f"manifest {action}")
    roots = parser.add_mutually_exclusive_group()
    roots.add_argument("--repo-root", type=Path)
    if action == "migrate":
        roots.add_argument("--from", type=Path, dest="source")
        parser.add_argument(
            "--publisher", help="Publisher slug (default: directory name)"
        )
    if action == "validate":
        parser.add_argument("--terminology", action="store_true")
        parser.add_argument(
            "--vendor-root",
            action="append",
            default=[],
            metavar="ID=PATH",
            help="Explicit offline vendor checkout (no fetching)",
        )
    if action == "legacy":
        parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    try:
        return operation(
            resolve_repo_root(
                override=getattr(args, "source", None) or args.repo_root, parser=parser
            ),
            args,
        )
    except (OSError, TypeError, ValueError) as error:
        print(f"manifest {action}: {error}")
        return 1


def validate(argv: list[str] | None = None) -> int:
    """Validate the manifest, optionally with docs terminology and local vendors.

    Args:
        argv: CLI arguments.

    Returns:
        Zero for valid input, one for any error diagnostic.
    """

    def operation(root: Path, args: argparse.Namespace) -> int:
        """Validate offline declarations and report warnings separately."""
        findings = list(
            validate_inventory(root, vendor_roots=vendor_roots(args.vendor_root))
        )
        if args.terminology:
            findings.extend(
                lint_terminology(root, read_document(root / "ai-skills.yaml"))
            )
        for finding in findings:
            severity = "warning" if finding.warning else "error"
            print(f"{severity} {finding.code} {finding.location}: {finding.message}")
        return int(any(not item.warning for item in findings))

    return _run(argv, action="validate", operation=operation)


def migration(argv: list[str] | None = None) -> int:
    """Create a manifest once from the repository's old registries.

    Args:
        argv: CLI arguments.

    Returns:
        Zero on successful migration.
    """

    def operation(root: Path, args: argparse.Namespace) -> int:
        """Perform the one-shot migration."""
        migrate(
            root,
            publisher=args.publisher or (root.resolve().name if args.source else None),
        )
        return 0

    return _run(argv, action="migrate", operation=operation)


def legacy(argv: list[str] | None = None) -> int:
    """Generate legacy files or check deterministic bytes for drift.

    Args:
        argv: CLI arguments.

    Returns:
        Legacy generator status.
    """
    return _run(
        argv,
        action="legacy",
        operation=lambda root, args: write_legacy(root, check=args.check),
    )
