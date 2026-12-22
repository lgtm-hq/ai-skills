"""Resolve managed selections independently of the caller's working directory."""

import argparse
import hashlib
import json
import os
import sys
from dataclasses import replace
from pathlib import Path

from ai_skills_engine.install import attestation
from ai_skills_engine.install.artifact_index import parse_index
from ai_skills_engine.install.codex import host as codex_host
from ai_skills_engine.install.delivery import check_journal, deliver, rollback
from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.gateway import DIRECTORIES, Gateway, pending_imports
from ai_skills_engine.install.native import scoped_path
from ai_skills_engine.install.plan import Command, Plan, Request, plan
from ai_skills_engine.install.policy import Policy, load_policy
from ai_skills_engine.install.profile import Profile, default_path, load_profile
from ai_skills_engine.install.transport import resolve


def _source(
    request: Request, profile: Profile, explicit: str | None
) -> tuple[str, bool]:
    """Reuse the recorded pin unless the launcher supplied the original default."""
    packaged = os.environ.get("_AI_SKILLS_SOURCE")
    default = not explicit
    if request.command is Command.UPDATE:
        selected = profile.artifacts.keys() | request.legacy_ids
        if request.skills or request.vendor or request.bundle:
            from ai_skills_engine.install.legacy import select_packages

            selected = set(
                select_packages(
                    packages=sorted(selected),
                    skills=request.skills,
                    vendor=request.vendor,
                    bundle=request.bundle,
                )
            )
        importing = selected & request.legacy_ids
        records = [profile.receipts.get(key, {}) for key in selected - importing]
        if not selected or any("transport" not in record for record in records):
            raise InstallError("update requires managed receipts, run install first")
        if importing and request.frozen:
            raise InstallError("gateway imports need verified pins, omit --frozen")
        if (
            not explicit
            and importing
            and any(not item["defaultSource"] for item in records)
        ):
            raise InstallError("multiple sources: update one --bundle at a time")
        if not explicit and records:
            sources = {
                (record["transport"] + ":" + record["ref"], record["defaultSource"])
                for record in records
            }
            if len(sources) != 1 and (
                request.frozen or not all(item[1] for item in sources)
            ):
                raise InstallError("multiple sources: update one --bundle at a time")
            recorded, default = sources.pop()
            explicit = packaged if default and not request.frozen else recorded
    source = explicit or packaged
    if not source:
        raise InstallError("no artifact directory; pass --from or --artifacts")
    if source.startswith("file:") and source[5:]:
        source = "file:" + str(Path(source[5:]).absolute())
    return source, default


def _versions(versions: dict[str, str | None], version: str) -> str:
    """Summarize installed and target catalog versions for the picker."""
    installed = sorted({item for item in versions.values() if item})
    return f"installed={','.join(installed) or 'none'} target={version}"


def _interactive() -> bool:
    """Only prompt on a terminal. Windows isatty() also accepts NUL."""
    try:
        if sys.stdin is None or sys.stdin.closed:
            return False
        if sys.platform == "win32":
            import ctypes.wintypes
            import msvcrt

            handle = msvcrt.get_osfhandle(sys.stdin.fileno())
            mode = ctypes.wintypes.DWORD()
            return bool(
                ctypes.windll.kernel32.GetConsoleMode(
                    ctypes.wintypes.HANDLE(handle), ctypes.byref(mode)
                )
            )
        return sys.stdin.isatty()
    except Exception:  # noqa: BLE001 - any failed stdin probe must skip prompts
        return False


def _prompt(message: str) -> tuple[str, ...]:
    """Treat EOF like an empty selection so the usual defaults still apply."""
    try:
        return tuple(input(message).split())
    except EOFError:
        return ()


def _selection(request: Request, ids: list[str], yes: bool) -> Request:
    """Make interactive selections explicit and keep noninteractive defaults narrow."""
    if request.command == Command.UPDATE:
        return request
    agents = request.agents
    selected = request.skills
    if not agents and not yes and _interactive():
        agents = _prompt("Agents (" + ", ".join(DIRECTORIES) + "), space separated: ")
    if not agents and request.scope == "user":
        agents = tuple(
            host
            for host, directory in DIRECTORIES.items()
            if (Path.home() / directory).parent.is_dir()
        )
    if not agents:
        raise InstallError("select an agent with -a")
    if not selected and not request.vendor:
        selected = tuple(key for key in ids if key.startswith("lgtm-hq/"))
        if not selected:
            selected = tuple(ids)
        if not yes and _interactive():
            print("\n".join(ids))
            selected = (
                _prompt("Bundles (space separated, Enter for defaults): ") or selected
            )
    return replace(request, agents=agents, skills=selected)


def managed(
    request: Request, args: argparse.Namespace, *, listing: bool = False
) -> Plan | None:
    """Verify a pinned catalog and apply one managed generation.

    Args:
        request: Parsed selection and consumer paths.
        args: Presentation and transport flags.
        listing: Display available versions without committing.

    Returns:
        Verified plan, or None for a listing.

    Raises:
        InstallError: For invalid source, version or destination selection.
    """
    if not listing:
        check_journal(request.profile_path)
    profile = load_profile(request.profile_path)
    policy = load_policy(
        repo_root=request.repo_root,
        profile_path=request.profile_path,
        profile=profile.policy,
        env=os.environ,
    )
    if request.scope == "project":
        user_path = args.profile or default_path(env=os.environ, home=Path.home())
        user = load_profile(user_path)
        if user.policy:
            policy = Policy((*policy.sources, (str(user_path), user.policy)))
        request = replace(
            request,
            denies=(*request.denies, *user.deny),
            excludes=(*request.excludes, *user.exclude),
        )
    if request.mode:
        for host in request.agents:
            policy.require_modes(host, {request.mode})
    gateway = pending_imports(profile) if request.scope == "user" else Gateway()
    request = replace(request, legacy_ids=frozenset(gateway.plugins))
    source, default = _source(request, profile, args.source)
    if getattr(args, "migrate", None) and not default:
        default = all(profile.receipts[key]["defaultSource"] for key in request.skills)
    with resolve(source, policy) as (directory, version):
        path = directory / "index.json"
        raw = path.read_bytes()
        index = parse_index(raw, source=str(path))
        if version and version != index["engineVersion"]:
            raise InstallError("catalog does not match pinned release")
        version = index["engineVersion"]
        if (
            not source.startswith("file:")
            or default
            or (directory / "index.json.sigstore.json").exists()
        ):
            policy = Policy(
                (*policy.sources, ("release", {"attestation": {"required": True}})),
                tag=f"v{version}",
            )
            attestation.verify_subject(
                path=path,
                digest="sha256:" + hashlib.sha256(raw).hexdigest(),
                origin=attestation.publisher_origin(index),
                policy=policy,
                tag=policy.tag,
            )
        args.installed = {
            key: record.get("version") for key, record in profile.receipts.items()
        }
        for key, plugin in gateway.plugins.items():
            previous = plugin.get("version")
            if isinstance(previous, str) and previous.isprintable():
                args.installed[key] = previous
        args.target = version
        if not args.json:
            print(_versions(args.installed, version))
        ids = [record["id"] for record in index["packages"]]
        if listing:
            if args.json:
                print(
                    json.dumps(
                        {
                            "target": version,
                            "packages": [
                                {
                                    "id": key,
                                    "installed": args.installed.get(key),
                                }
                                for key in ids
                            ],
                        }
                    )
                )
                return None
            for key in ids:
                installed = args.installed.get(key) or "none"
                print(f"{key}\tinstalled={installed}\ttarget={version}")
            return None
        request = _selection(replace(request, artifacts=directory), ids, args.yes)
        result = plan(request, effective=policy)
        if path.read_bytes() != raw:
            raise InstallError("catalog changed during verification")
        return deliver(
            request,
            result,
            profile,
            policy,
            source,
            gateway,
            default=default,
            dry_run=args.dry_run or request.frozen,
        )


def _migrate(path: Path, args: argparse.Namespace) -> None:
    """Replay the original selection and pins without turning migration into update."""
    from ai_skills_engine.install.cli import _consumer_root

    profile = load_profile(path)
    sources = {
        key: f"{record['transport']}:{record['ref']}"
        for key, record in profile.receipts.items()
        if "codex" in record.get("hosts", []) and "codex" not in record
    }
    legacy = [
        key
        for key, record in pending_imports(profile).plugins.items()
        if "codex" in record.get("agents", {})
    ]
    if not sources and not legacy:
        raise InstallError("no managed exploded Codex skills to migrate")
    if len(set(sources.values())) > 1 or (sources and legacy):
        raise InstallError("Codex migration requires one pinned catalog")
    args.source = next(iter(sources.values()), None)
    args.dry_run = False
    result = managed(
        Request(
            command=Command.INSTALL,
            agents=("codex",),
            scope="user",
            mode="native-plugin",
            skills=tuple(sorted([*sources, *legacy])),
            artifacts=Path("."),
            profile_path=path,
            repo_root=_consumer_root(),
        ),
        args,
    )
    if result:
        print("migrated\tcodex")


def maintenance(argv: list[str] | None = None, *, doctor: bool = False) -> int:
    """Report artifact receipts or restore the previous user generation.

    Args:
        argv: CLI arguments.
        doctor: Inspect instead of reverting.

    Returns:
        Command status.
    """
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--global", dest="user", action="store_true")
    parser.add_argument("--project", action="store_true")
    parser.add_argument("--scope", choices=["user", "project"])
    if doctor:
        parser.add_argument("-a", "--agent", action="append", default=[])
        parser.add_argument("-y", "--yes", action="store_true")
        actions = parser.add_mutually_exclusive_group()
        actions.add_argument("--migrate", choices=["codex"])
        actions.add_argument("--repair", action="store_true")
        actions.add_argument("--report", action="store_true")
        parser.add_argument("--host", choices=sorted(DIRECTORIES))
        parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    path = args.profile or default_path(env=os.environ, home=Path.home())
    if args.project or args.scope == "project":
        if args.user or args.scope == "user" or (doctor and args.migrate):
            parser.error("conflicting maintenance scopes")
        path = scoped_path(path, "project")
    try:
        if doctor:
            if args.report:
                from ai_skills_engine.parity.report import report

                report(
                    load_profile(path),
                    hosts=[args.host] if args.host else args.agent,
                    yes=args.yes,
                    as_json=args.json,
                )
                return 0
            if args.host or args.json:
                parser.error("--host and --json require --report")
            if args.migrate:
                if set(args.agent) - {"codex"}:
                    parser.error("--migrate codex only accepts -a codex")
                _migrate(path, args)
                return 0
            try:
                profile = load_profile(path)
            except InstallError:
                for host in args.agent or DIRECTORIES:
                    print(f"host\t{host}\tmode=unknown")
                raise
            for host in args.agent or DIRECTORIES:
                mode = (
                    "native-plugin"
                    if any(host in record for record in profile.receipts.values())
                    else "user-explode"
                )
                if host == "codex":
                    capable = codex_host.probe()
                    print(
                        f"host\t{host}\tmode={mode}\tplugin-capable={str(capable).lower()}"
                    )
                else:
                    print(f"host\t{host}\tmode={mode}")
            for key, record in profile.receipts.items():
                print(
                    f"artifact\t{key}\t{record['digest']}\tattestation={record['attestation']}"
                )
            if args.repair:
                raise InstallError("repair unavailable for managed artifacts")
        else:
            rollback(path)
    except (OSError, ValueError) as error:
        print(
            str(error),
            file=(
                sys.stdout
                if doctor and not args.repair and not args.report and not args.migrate
                else sys.stderr
            ),
        )
        return 1
    return 0
