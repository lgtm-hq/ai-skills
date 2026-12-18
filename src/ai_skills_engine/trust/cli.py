"""Review local artifact metadata and edit consumer grants with explicit consent."""

import argparse
import json
import os
import stat
import sys
from pathlib import Path

import yaml

from ai_skills_engine.atomic_write import atomic_write
from ai_skills_engine.install.artifact_index import load_catalog
from ai_skills_engine.install.cli import ARTIFACTS_ENV, _consumer_root
from ai_skills_engine.install.deny import denied
from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.filter import ClosureError, filter_inventory
from ai_skills_engine.install.inventory import Inventory, merge_indexes
from ai_skills_engine.install.policy import (
    Document,
    Policy,
    load_policy,
    validate_policy,
)
from ai_skills_engine.install.profile import (
    PROFILE_API_VERSION,
    Profile,
    default_path,
    load_profile,
    profile_lock,
)
from ai_skills_engine.install.selectors import DenyRule
from ai_skills_engine.manifest.edit import patch_document
from ai_skills_engine.manifest.policy import role_block_reason
from ai_skills_engine.manifest.policy_schema import policy_schema
from ai_skills_engine.registry.registry import load_unique_yaml_text
from ai_skills_engine.trust.evaluate import evaluate, grants, proposal
from ai_skills_engine.trust.surface import EXECUTABLE


def _catalog() -> str | None:
    """Locate an explicit or packaged local catalog without acquiring anything."""
    return os.environ.get(ARTIFACTS_ENV) or os.environ.get("_AI_SKILLS_CATALOG")


def artifact_plan(args: list[str]) -> bool:
    """Leave offline author selection available alongside install planning.

    Args:
        args: Plan arguments.

    Returns:
        Whether an artifact catalog was supplied.
    """
    return any(arg.split("=")[0] == "--artifacts" for arg in args) or (
        bool(_catalog()) and not any(arg.startswith("--vendor-root") for arg in args)
    )


def _inventory(directory: Path | None, policy: Policy) -> Inventory:
    """Open just the local artifact metadata under consumer transport policy.

    Args:
        directory: Explicit or packaged artifact directory.
        policy: Merged consumer restrictions.

    Returns:
        Schema-checked catalog.

    Raises:
        ValueError: If no catalog is available.
    """
    if not directory:
        raise ValueError("specify --artifacts DIR or AI_SKILLS_ARTIFACTS")
    policy.require_transport("file")
    return merge_indexes([load_catalog(directory)])


def _plan(
    inventory: Inventory, policy: Policy, profile: Profile, *, machine: bool
) -> None:
    """Show additions and a complete grant for each remediable refusal.

    Args:
        inventory: Validated catalog metadata.
        policy: Consumer restrictions.
        profile: Local excludes and denies.
        machine: Emit a JSON report.

    Raises:
        ClosureError: After reporting the grants needed by a blocked dependency.
    """
    failure = None
    try:
        result = filter_inventory(
            inventory,
            excludes=profile.exclude,
            denies=[DenyRule(origin=value, source="profile") for value in profile.deny],
            policy=policy,
        )
        removed = dict(result.removed)
    except ClosureError as error:
        failure = error
        removed = dict(error.removed)
        for violation in error.violations:
            removed[violation.capability] = (
                f"policy-blocked: requires {violation.target}"
            )
    report: list[Document] = []
    for key, record in sorted(inventory.capabilities.items()):
        reason = removed.get(key)
        entry: Document = {"id": key, "state": "keep"}
        if reason:
            state, _, detail = reason.partition(": ")
            entry.update(state=state, reason=detail or reason)
        if reason and reason.startswith("policy-blocked: trust-"):
            code, delta = evaluate(record=record, policy=policy)
            if code != "trust-forbidden":
                entry.update(delta=delta, grant=proposal(record))
        report.append(entry)
        if not machine:
            print(f"{key}\t{reason or 'keep'}")
            if "grant" in entry:
                print("surface delta", json.dumps(entry["delta"], sort_keys=True))
                print(
                    yaml.safe_dump({"policy": {"trust": {"grants": [entry["grant"]]}}})
                )
    if machine:
        print(json.dumps(report, sort_keys=True))
    if failure:
        raise failure


def _review(*, root: Path, path: Path, directory: Path | None, key: str) -> Document:
    """Reload the catalog and all policy inputs before offering or saving a grant.

    Args:
        root: Repository whose policy applies.
        path: Selection profile, including persistent origin denies.
        directory: Local artifact catalog.
        key: Qualified capability ID.

    Returns:
        The complete proposal and its validated launcher classifications.

    Raises:
        InstallError: For a prohibited or unknown executable.
    """
    profile = load_profile(path)
    policy = load_policy(
        repo_root=root, profile_path=path, profile=profile.policy, env=os.environ
    )
    inventory = _inventory(directory=directory, policy=policy)
    record = inventory.capabilities.get(key)
    if not record or record["role"] not in EXECUTABLE:
        raise InstallError(f"Unknown executable: {key}")
    rules = [DenyRule(origin=value, source="profile") for value in profile.deny]
    hit = denied(
        record["lineage"],
        subject=key,
        rules=[*policy.denies, *rules],
        allows=policy.allows,
    )
    if hit:
        raise InstallError(f"policy-blocked: {hit.reason()}")
    roles = policy.roles
    if roles is not None and record["role"] not in roles:
        raise InstallError(
            "policy-blocked: "
            + role_block_reason(
                role=record["role"], rules=policy.role_rules(record["role"])
            )
        )
    reason, _ = evaluate(record=record, policy=policy)
    if reason not in {
        None,
        "trust-missing",
        "trust-origin-changed",
        "trust-digest-changed",
        "trust-new-surface",
    }:
        raise InstallError(f"policy-blocked: {reason}")
    return {"grant": proposal(record), "launchers": record["execSurface"]["launchers"]}


def _edit(path: Path, target: str, key: str, grant: Document | None) -> None:
    """Update the chosen source while the caller holds its profile lock.

    Args:
        path: Consumer policy location.
        target: Profile, repo or explicit org file.
        key: Qualified capability ID.
        grant: Replacement approval, or None for revocation.

    Raises:
        ValueError: For an unsafe target, invalid policy or missing approval.
        InstallError: For a malformed policy document.
    """
    if path.is_symlink() or (target != "profile" and not path.is_file()):
        raise ValueError(f"Expected a regular consumer file: {path}")
    exists = path.exists()
    text = path.read_text(encoding="utf-8") if exists else ""
    data = (
        load_unique_yaml_text(text=text, source=str(path))
        if exists
        else {"apiVersion": PROFILE_API_VERSION}
    )
    if not isinstance(data, dict):
        raise InstallError(f"{path}: expected a mapping")
    version = policy_schema()["properties"]["apiVersion"]["const"]
    doc = (
        data
        if target == "org"
        else data.setdefault(
            "policy", {"apiVersion": version} if target == "profile" else {}
        )
    )
    validate_policy(doc, source=str(path), repo=target == "repo")
    trust = doc.setdefault("trust", {})
    if trust == "forbid":
        raise ValueError(f"trust is forbidden by {path}")
    before = trust.get("grants", [])
    after = [item for item in before if item["capability"] != key]
    if grant is not None:
        after.append(grant)
    elif before == after:
        raise ValueError(f"No grant for {key} in {path}")
    if after:
        trust["grants"] = after
    else:
        trust.pop("grants")
        if not trust:
            doc.pop("trust")
    validate_policy(doc, source=str(path), repo=target == "repo")
    updated = patch_document(text=text, data=data) if exists else yaml.safe_dump(data)
    mode = stat.S_IMODE(path.stat().st_mode) if exists else 0o600
    atomic_write(path=path, data=updated.encode(), mode=mode)


def run(argv: list[str] | None = None, *, planning: bool = False) -> int:
    """Display trust decisions or manage a consumer's approvals.

    Args:
        argv: Command arguments.
        planning: Show the artifact plan.

    Returns:
        Zero on success, one on refusal.
    """
    parser = argparse.ArgumentParser(prog="sk plan" if planning else "sk trust")
    parser.add_argument("--repo-root", type=Path)
    parser.add_argument("--artifacts", type=Path, default=_catalog())
    parser.add_argument("--profile", type=Path)
    if planning:
        parser.add_argument("--json", action="store_true")
    else:
        parser.add_argument("action", choices=("list", "grant", "revoke"))
        parser.add_argument("id", nargs="?")
        parser.add_argument(
            "--target", choices=("profile", "repo", "org"), default="profile"
        )
    args = parser.parse_args(argv)
    try:
        root = args.repo_root or _consumer_root()
        path = args.profile or default_path(env=os.environ, home=Path.home())
        if planning or args.action == "list":
            profile = load_profile(path)
            policy = load_policy(
                repo_root=root,
                profile_path=path,
                profile=profile.policy,
                env=os.environ,
            )
            if planning:
                inventory = _inventory(directory=args.artifacts, policy=policy)
                _plan(inventory, policy, profile, machine=args.json)
            else:
                for source, item in grants(policy):
                    print(source, json.dumps(item, sort_keys=True), sep="\t")
            return 0
        if not args.id:
            parser.error("expected a capability ID")
        target = path
        if args.target == "repo":
            target = root / "ai-skills.yaml"
        if args.target == "org":
            if not os.environ.get("AI_SKILLS_POLICY"):
                raise ValueError("--target org requires AI_SKILLS_POLICY")
            target = Path(os.environ["AI_SKILLS_POLICY"])
        if args.action == "revoke":
            with profile_lock(target):
                _edit(path=target, target=args.target, key=args.id, grant=None)
            return 0
        review = _review(root=root, path=path, directory=args.artifacts, key=args.id)
        print(json.dumps(review, indent=2))
        try:
            answer = input(f"Grant in {target}? [y/N] ")
        except EOFError:
            return 1
        if answer.strip().lower() not in {"y", "yes"}:
            return 1
        with profile_lock(target):
            if review != _review(
                root=root, path=path, directory=args.artifacts, key=args.id
            ):
                raise InstallError(
                    "Executable changed during confirmation. Review it again."
                )
            _edit(path=target, target=args.target, key=args.id, grant=review["grant"])
        return 0
    except (ValueError, OSError, EOFError) as error:
        print(error, file=sys.stderr)
        return 1
