"""Install-plane checks against the offline qualification snapshot."""

import os
import platform
import re
import shutil
import subprocess  # nosec B404 - fixed host version queries only
import sys
from datetime import date

from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.strict_json import load_object
from ai_skills_engine.parity.contract import ENGINE, Document, reasons, validate
from ai_skills_engine.parity.versions import interval

_BINARIES = {
    "claude-code": "claude",
    "codex": "codex",
    "copilot": "copilot",
    "cursor": "cursor",
}


def product(host: str) -> Document:
    """Identify the managed destination independently of the artifact.

    Args:
        host: Requested host.

    Returns:
        Product, interface, policy dimension, exact OS and observed release.

    Raises:
        InstallError: For an invalid host policy marker.
    """
    binary = _BINARIES.get(host)
    executable = shutil.which(binary) if binary else None
    version = None
    if executable:
        try:
            result = subprocess.run(  # nosec B603 - allowlisted executable, fixed argv
                [executable, "--version"],
                capture_output=True,
                timeout=5,
                stdin=subprocess.DEVNULL,
                check=True,
            )
            match = re.search(rb"\b\d+\.\d+(?:\.\d+)?(?:[-+][\w.-]+)?", result.stdout)
            if match:
                version = match[0].decode("ascii")
        except (OSError, subprocess.SubprocessError):
            version = None
    identity: Document = {
        "host": host,
        "interface": "ide" if host == "cursor" else "cli",
        "os": f"{sys.platform}-{platform.machine().lower()}",
        "version": version,
    }
    if host == "cursor":
        marker = os.getenv("AI_SKILLS_CURSOR_ALLOW_LOCAL_PLUGIN_IMPORTS")
        if marker not in (None, "true", "false"):
            raise InstallError(
                "AI_SKILLS_CURSOR_ALLOW_LOCAL_PLUGIN_IMPORTS must be true or false"
            )
        identity["policy"] = (
            "local-plugin-import-disabled" if marker == "false" else "none"
        )
    return identity


def effective_state(
    cell: Document, *, today: date, digest: str, version: str | None
) -> str:
    """Evaluate the evidence at use time, with missing observations failing closed.

    Args:
        cell: Compiled assessment.
        today: Evaluation date.
        digest: Current adapter source digest.
        version: Installed host version.

    Returns:
        Current cell state, or unverified when stale or unqualified.
    """
    if (
        not version
        or cell["tier"] == "unverified"
        or date.fromisoformat(cell["checkedOn"]) > today
        or not interval(cell["versions"]).overlaps(interval(version))
        or reasons(cell, today=today, digest=digest, version=version)
    ):
        return "unverified"
    # An OS-independent policy definition can deny a route, never certify it.
    if cell["os"] == "*" or not cell.get("version"):
        return "policy-blocked" if cell["state"] == "policy-blocked" else "unverified"
    return str(cell["state"])


def require_parity(
    *, host: str, roles: set[str], mode: str, scope: str, verified: bool = False
) -> None:
    """Authorize only current, fully supported routes under strict policy.

    Args:
        host: Requested product.
        roles: Roles retained for the host.
        mode: Effective delivery mode.
        scope: Effective scope.
        verified: Require verified tier even outside strict policy.

    Raises:
        InstallError: For unavailable or ambiguous qualification.
    """
    if not roles:
        return
    path = ENGINE / "data/parity.json"
    try:
        matrix = load_object(path.read_bytes(), source="parity.json")
        validate(matrix, "compiled")
    except (ValueError, OSError) as exc:
        raise InstallError(
            f"policy-blocked: parity {host}/{scope}/{mode}: {exc}"
        ) from exc
    # Avoid launching a host on implicit installs when no verified route exists.
    if verified and not roles <= {
        cell["role"]
        for cell in matrix["cells"]
        if cell["host"] == host
        and cell["scope"] == scope
        and cell["mode"] == mode
        and cell["tier"] == "verified"
        and cell["state"] == "supported"
    }:
        raise InstallError(
            f"policy-blocked: parity {host}/{scope}/{mode}: "
            f"unverified {','.join(sorted(roles))}"
        )
    identity = product(host)
    version = identity.pop("version")
    system = identity.pop("os")
    identity.update(scope=scope, mode=mode)
    role = ",".join(sorted(roles))
    try:
        for role in sorted(roles):
            matches = [
                cell
                for cell in matrix["cells"]
                if cell["role"] == role
                and (not verified or cell["tier"] == "verified")
                and cell["os"] in (system, "*")
                and all(cell.get(k) == v for k, v in identity.items())
                and version
                and interval(cell["versions"]).overlaps(interval(version))
            ]
            # A matching platform-specific assessment takes precedence.
            matches = [cell for cell in matches if cell["os"] == system] or matches
            state = "unverified"
            if len(matches) == 1:
                state = effective_state(
                    matches[0],
                    today=date.today(),
                    version=version,
                    digest=matrix["adapterDigests"].get(host, ""),
                )
            if state != "supported":
                raise ValueError(f"{state} {role}")
    except (ValueError, OSError) as exc:
        route = "/".join(
            [
                host,
                identity["interface"],
                version or "unknown",
                system,
                scope,
                mode,
                role,
                identity.get("policy", "unassessed"),
            ]
        )
        raise InstallError(f"policy-blocked: parity {route}: {exc}") from exc
