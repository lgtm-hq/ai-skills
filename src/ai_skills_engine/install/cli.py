"""``ai-skills-engine install`` / ``update``: consume a resolved artifact.

Both commands verify package digests, subtract excludes and origin denies,
check every kept closure and only then persist the consumer profile. They
never resolve sources, versions or dependency edges. Managed user delivery
projects the verified selection and journals all destination writes.
"""

import argparse
import json
import os
import sys
from pathlib import Path

from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.managed import managed
from ai_skills_engine.install.native import scoped_path
from ai_skills_engine.install.plan import Command, Plan, Request, plan
from ai_skills_engine.install.profile import MODES, default_path, write_profile
from ai_skills_engine.install.selectors import parse_origin, parse_selector
from ai_skills_engine.registry.ingest_checks import safe_diagnostic

ARTIFACTS_ENV = "AI_SKILLS_ARTIFACTS"


def _parser(command: Command) -> argparse.ArgumentParser:
    """Build the shared install/update parser.

    Args:
        command: Command being parsed.

    Returns:
        Configured parser.
    """
    parser = argparse.ArgumentParser(prog=f"ai-skills-engine {command}")
    parser.add_argument(
        "--from",
        dest="source",
        help="Pinned npm:, release-asset:, git: or file: catalog",
    )
    parser.add_argument(
        "--artifacts", type=Path, help=f"Artifact directory (default: ${ARTIFACTS_ENV})"
    )
    parser.add_argument("--profile", type=Path, help="Consumer profile path")
    parser.add_argument("--repo-root", type=Path, help="Directory with ai-skills.lock")
    parser.add_argument("--digest", action="append", default=[])
    parser.add_argument("--frozen", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    selectors = parser.add_mutually_exclusive_group()
    selectors.add_argument(
        "--bundle",
        dest="bundles",
        metavar="ID",
        action="append",
        default=[],
        help="Select a whole skill bundle by ID or publisher/package. "
        "Repeat --bundle for multiple bundles.",
    )
    selectors.add_argument(
        "--skill",
        dest="bundles",
        metavar="ID",
        action="append",
        help="Alias for --bundle.",
    )
    parser.add_argument("--vendor")
    parser.add_argument("-a", "--agent", action="append", default=[])
    parser.add_argument("-g", "--global", dest="global_scope", action="store_true")
    parser.add_argument("--project", action="store_true")
    parser.add_argument("--scope", choices=("user", "project"))
    parser.add_argument("--mode", choices=sorted(MODES))
    parser.add_argument("--projector", choices=("native", "explode"))
    parser.add_argument("-y", "--yes", action="store_true")
    if command is Command.INSTALL:
        parser.add_argument("--exclude", action="append", default=[])
        parser.add_argument("--deny-origin", action="append", default=[])
    return parser


def _consumer_root() -> Path:
    """Find a containing work tree without running git or following artifact paths."""
    cwd = Path.cwd()
    for candidate in (cwd, *cwd.parents):
        try:
            (candidate / ".git").lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise InstallError(f"cannot inspect {candidate}: {exc}") from exc
        return candidate
    return cwd


def _request(command: Command, args: argparse.Namespace) -> Request:
    """Validate parsed arguments into a request.

    Args:
        command: Command.
        args: Parsed arguments.

    Returns:
        Typed request.

    Raises:
        InstallError: For a missing artifact directory or invalid values.
    """
    if args.global_scope and args.project:
        raise InstallError("Choose only one scope: --global or --project")
    legacy = "user" if args.global_scope else "project" if args.project else None
    if args.scope and legacy and args.scope != legacy:
        raise InstallError(
            f"--scope {args.scope} contradicts the --global/--project flag"
        )
    scope = args.scope or legacy
    mode = args.mode
    if args.projector:
        projected = (
            "native-plugin"
            if args.projector == "native"
            else ("repo-materialize" if scope == "project" else "user-explode")
        )
        if mode and mode != projected:
            raise InstallError("--mode contradicts --projector")
        mode = projected
    if mode == "native-plugin" and "codex" in args.agent and scope != "user":
        raise InstallError(
            "Codex native-plugin requires --scope user. "
            "Use repo-materialize for project scope"
        )
    if (
        mode == "native-plugin"
        and args.agent
        and set(args.agent) <= {"cursor", "claude-code"}
    ):
        scope = scope or "user"
    if scope == "project" and mode == "native-plugin" and "cursor" in args.agent:
        raise InstallError(
            "adapter-missing: Cursor does not load project native plugins"
        )
    artifacts = args.artifacts or (
        Path(os.environ[ARTIFACTS_ENV]) if os.environ.get(ARTIFACTS_ENV) else None
    )
    if args.source and args.artifacts:
        raise InstallError("choose --from or --artifacts")
    args.managed = bool(
        args.source
        or artifacts is None
        or scope == "user"
        or (
            scope == "project"
            and (mode == "native-plugin" or command == Command.UPDATE)
        )
    )
    if artifacts and not args.source:
        args.source = "file:" + str(artifacts)
    path = args.profile or default_path(env=os.environ, home=Path.home())
    if args.managed and scope == "project":
        if args.repo_root and args.repo_root.resolve() != _consumer_root():
            raise InstallError("run native install in the selected project")
        path = scoped_path(path, scope)
    return Request(
        command=command,
        agents=tuple(args.agent),
        scope=scope,
        mode=mode,
        artifacts=artifacts or Path("."),
        profile_path=path,
        repo_root=args.repo_root or _consumer_root(),
        excludes=tuple(parse_selector(item) for item in getattr(args, "exclude", [])),
        denies=tuple(parse_origin(item) for item in getattr(args, "deny_origin", [])),
        digests=tuple(args.digest),
        frozen=args.frozen,
        skills=tuple(args.bundles),
        vendor=args.vendor,
    )


def _report(
    command: Command, result: Plan, *, written: bool, path: Path
) -> dict[str, object]:
    """Describe a plan as JSON-compatible data.

    Args:
        command: Command.
        result: Completed plan.
        written: Whether the profile was written.
        path: Profile path.

    Returns:
        Report document.
    """
    return {
        "command": str(command),
        **({"operations": result.operations} if result.operations else {}),
        "packages": [
            {"id": item.id, "digest": item.digest, "pin": str(item.source)}
            for item in result.packages
        ],
        "kept": {
            "capabilities": list(result.result.capabilities),
            "resources": list(result.result.resources),
        },
        "removed": dict(result.result.removed),
        "omitted": {host: dict(items) for host, items in result.omitted.items()},
        "profile": {"path": str(path), "written": written, "changed": result.changed},
    }


def _profile_state(*, changed: bool, written: bool, frozen: bool) -> str:
    """Describe what happened to the profile, never hiding a pending change.

    Args:
        changed: Whether the plan's profile differs from the stored one.
        written: Whether this run wrote it.
        frozen: Whether ``--frozen`` suppressed the write.

    Returns:
        ``written``, ``unchanged``, ``not written (--frozen)`` or
        ``would be written (dry run)``.
    """
    if written:
        return "written"
    if not changed:
        return "unchanged"
    return "not written (--frozen)" if frozen else "would be written (dry run)"


def _print_text(
    command: Command, result: Plan, *, written: bool, frozen: bool, path: Path
) -> None:
    """Print the human-readable report, one tab-separated record per line.

    Args:
        command: Command.
        result: Completed plan.
        written: Whether the profile was written.
        frozen: Whether ``--frozen`` suppressed any write.
        path: Profile path.
    """
    for item in result.packages:
        print(f"verified\t{item.id}\t{item.digest}\t{item.source}")
    for key in result.result.capabilities:
        print(f"keep\t{key}")
    for key, reason in result.result.removed.items():
        print(f"remove\t{key}\t{reason}")
    for host, items in result.omitted.items():
        for key, reason in items.items():
            print(f"omit\t{host}\t{key}\t{reason}")
    for step in result.operations:
        print(f"native-plugin\tcompensating\t{json.dumps(step, sort_keys=True)}")
    state = _profile_state(changed=result.changed, written=written, frozen=frozen)
    print(f"{command}: profile {state}: {path}")


def run(command: Command, argv: list[str] | None, *, listing: bool = False) -> int:
    """Run install or update.

    Args:
        command: Command.
        argv: Command arguments.
        listing: Display catalog versions only.

    Returns:
        Zero on success, one when the install plane refuses the input.
    """
    args = _parser(command).parse_args(argv)
    try:
        request = _request(command, args)
        if args.managed or listing:
            resolved = managed(request, args, listing=listing)
            if resolved is None:
                return 0
            result = resolved
        else:
            result = plan(request)
        written = result.changed and not (args.dry_run or args.frozen)
    except (ValueError, OSError, EOFError) as error:
        print(f"{command}: {safe_diagnostic(str(error))}", file=sys.stderr)
        return 1
    if written and not args.managed:
        try:
            write_profile(request.profile_path, result.profile)
        except (OSError, InstallError) as error:
            message = f"cannot write profile {request.profile_path}: {error}"
            print(f"{command}: {safe_diagnostic(message)}", file=sys.stderr)
            return 1
    if args.json:
        report = _report(command, result, written=written, path=request.profile_path)
        if args.managed:
            report.update(installed=args.installed, target=args.target)
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        _print_text(
            command,
            result,
            written=written,
            frozen=args.frozen,
            path=request.profile_path,
        )
    return 0


def install_main(argv: list[str] | None = None) -> int:
    """Entry point for ``install``.

    Args:
        argv: Command arguments.

    Returns:
        Exit status.
    """
    return run(Command.INSTALL, argv)


def update_main(argv: list[str] | None = None) -> int:
    """Entry point for ``update``.

    Args:
        argv: Command arguments.

    Returns:
        Exit status.
    """
    return run(Command.UPDATE, argv)


def remove_main(argv: list[str] | None = None) -> int:
    """Remove selected managed user projections without resolving a catalog.

    Args:
        argv: Command arguments.

    Returns:
        Zero on success, one on refusal.
    """
    from ai_skills_engine.install.delivery import remove
    from ai_skills_engine.install.gateway import DIRECTORIES

    parser = argparse.ArgumentParser(prog="sk remove")
    parser.add_argument("--profile", type=Path)
    parser.add_argument("-g", "--global", dest="user", action="store_true")
    parser.add_argument("--scope", choices=["user", "project"])
    parser.add_argument("--project", action="store_true")
    parser.add_argument(
        "-a", "--agent", action="append", choices=sorted(DIRECTORIES), default=[]
    )
    parser.add_argument("--bundle", "--skill", action="append", default=[])
    parser.add_argument("--vendor")
    parser.add_argument("-y", "--yes", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        if (args.project or args.scope == "project") and (
            args.user or args.scope == "user"
        ):
            raise InstallError("conflicting removal scopes")
        if not (args.user or args.scope or args.project):
            raise InstallError("managed remove requires --global or --scope user")
        if not (args.agent or args.bundle or args.vendor):
            raise InstallError("select --agent, --bundle or --vendor to remove")
        path = args.profile or default_path(env=os.environ, home=Path.home())
        path = scoped_path(path, "project" if args.project else args.scope)
        removed = remove(
            path,
            hosts=set(args.agent),
            bundles=args.bundle,
            vendor=args.vendor,
            dry_run=args.dry_run,
        )
        for key, host in removed:
            print(f"{'would remove' if args.dry_run else 'removed'}\t{key}\t{host}")
    except (OSError, ValueError) as error:
        print(f"remove: {safe_diagnostic(str(error))}", file=sys.stderr)
        return 1
    return 0
