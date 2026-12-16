"""Bind offline Sigstore verification to the bytes consumed by the engine."""

import json
import os
import shutil
import subprocess  # nosec B404 - packaged verifier only, never shell commands
import sys
from pathlib import Path
from typing import Any

from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.policy import Policy


def publisher_origin(index: dict[str, Any]) -> str:
    """Identify the final publisher of the root package.

    Args:
        index: Verified package index.

    Returns:
        Unique publishing origin.

    Raises:
        InstallError: For ambiguous publisher metadata.
    """
    origins: set[str] = {
        record["lineage"][-1]["origin"]
        for package in index["packages"]
        if index["rootPackage"] is None or package["id"] == index["rootPackage"]
        for item in (*package["capabilities"], *package["resources"])
        for record in item["lineage"]
        if record["lineage"]
    }
    if len(origins) != 1:
        raise InstallError("missing origin identity: no unique publishing origin")
    return origins.pop()


def _verifier() -> list[str]:
    """Use the launcher's local runtime or the standalone payload's companion."""
    name = "verify-artifact.exe" if os.name == "nt" else "verify-artifact"
    executable = Path(sys.executable).with_name(name)
    if executable.is_file():
        return [str(executable)]
    runtime = os.environ.get("_AI_SKILLS_JS_RUNTIME")
    helper = os.environ.get("_AI_SKILLS_VERIFIER")
    if (
        runtime
        and helper
        and Path(runtime).is_absolute()
        and Path(helper).is_absolute()
    ):
        flags = ["--no-install"] if Path(runtime).stem == "bun" else []
        return [runtime, *flags, helper]
    # Author checkout only. Consumers never search PATH for the verifier.
    checkout = Path(__file__).resolve().parents[3]
    source = checkout / "npm/ai-skills/lib/verify-artifact.ts"
    if (checkout / "src/ai_skills_engine/install/attestation.py").resolve() == Path(
        __file__
    ).resolve() and source.is_file():
        bun = shutil.which("bun")
        if bun:
            return [bun, "--no-install", str(source)]
    raise InstallError("offline attestation verifier unavailable; use sk")


def verify_attestation(
    *, path: Path, digest: str, index: dict[str, Any], policy: Policy
) -> str:
    """Require a verified signature for every present or mandatory bundle.

    Args:
        path: Tar path used for sidecar discovery.
        digest: SHA-256 of exactly the bytes from which the index was parsed.
        index: Schema-validated embedded index.
        policy: Consumer restrictions, never supplied by the artifact.

    Returns:
        Attestation state for the package receipt.

    Raises:
        InstallError: For missing required or unverifiable provenance.
    """
    bundle = path.with_name(path.name + ".sigstore.json")
    try:
        bundle.lstat()
    except FileNotFoundError as error:
        if policy.attestation_required:
            raise InstallError(f"missing bundle {bundle.name}") from error
        return "none"
    except OSError as error:
        raise InstallError(f"unreadable bundle {bundle.name}") from error
    return verify_subject(
        path=path,
        digest=digest,
        origin=publisher_origin(index),
        policy=policy,
        tag=policy.tag,
    )


def verify_subject(
    *, path: Path, digest: str, origin: str, policy: Policy, tag: str | None = None
) -> str:
    """Verify one named subject with the same offline verifier as install.

    Args:
        path: Release file with checksum and Sigstore sidecars.
        digest: Digest of the bytes being consumed.
        origin: Expected signing repository.
        policy: Independent trust constraints.
        tag: Exact release tag, when consuming a distribution.

    Returns:
        Verified state.

    Raises:
        InstallError: For an unavailable verifier or untrusted signature.
    """
    request = {
        "path": str(path),
        "digest": digest,
        "origin": origin,
        **({"tag": tag} if tag else {}),
        # Once observed, a bundle may never disappear and become optional.
        "policy": {"required": True, "rules": policy.attestation_rules},
    }
    try:
        result = subprocess.run(  # nosec B603 - payload argv, all inputs on stdin
            _verifier(),
            input=json.dumps(request),
            text=True,
            capture_output=True,
            timeout=30,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise InstallError("offline attestation verifier failed") from error
    if result.stdout != "verified":
        reason = result.stdout.removeprefix("failed:")
        raise InstallError(f"{path.name}: {reason or 'invalid signature'}")
    return "verified"
