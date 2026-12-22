"""Read-only, receipt-bound observations for sk doctor --report."""

import hashlib
import json
import os
import stat
import sys
from datetime import date
from importlib.metadata import version
from pathlib import Path

import yaml

from ai_skills_engine.install import native as local
from ai_skills_engine.install.codex import envelope, plugin
from ai_skills_engine.install.codex import host as codex_host
from ai_skills_engine.install.config_keys import Config
from ai_skills_engine.install.config_text import fingerprint
from ai_skills_engine.install.gateway import unlinked
from ai_skills_engine.install.profile import Profile
from ai_skills_engine.install.projection import ROLE_DIRECTORIES, role_directory
from ai_skills_engine.parity.contract import Document, deadline, validate
from ai_skills_engine.parity.runtime import product


def _confirmed(host: str, role: str, package: str) -> bool:
    """Prompt on the terminal only and reserve stdout for the report."""
    if not sys.stdin.isatty():
        return False
    print(
        f"{host} {package}: did the {role} fire when invoked? [y/N] ",
        end="",
        file=sys.stderr,
        flush=True,
    )
    return sys.stdin.readline().strip().lower() in {"yes", "y"}


def _observation(
    identity: Document, record: Document, role: str, observed: str, today: date
) -> Document:
    """Describe what was checked, without asserting a full probe cycle."""
    passed = observed != "absent"
    step: Document = {
        "phase": "verify",
        "output": (
            "Installed files match receipt."
            if passed
            else "Missing or changed installed files."
        ),
    }
    result = {
        **identity,
        "role": role,
        "mode": record["mode"],
        "scope": record["scope"],
        "gatewayVersion": version("ai-skills"),
        "artifactDigest": record["digest"],
        "method": "doctor-report/1",
        "observed": observed,
        "state": "unverified",
        "lostFields": [],
        "policyMarkers": [],
        "checkedOn": today.isoformat(),
        "recheckBy": deadline(today).isoformat(),
        "notes": "Reason: removal and semantic fidelity were not tested.",
        "steps": [step],
    }
    if identity["interface"] == "ide":
        step.update(
            action="Verify managed files against artifact receipt", outcome="observed"
        )
        result["evidence"] = {
            "kind": "measured",
            "sources": [record["digest"]],
            "derivedFrom": [],
        }
        if identity["policy"] == "local-plugin-import-disabled":
            result["policyMarkers"] = ["Allow Local Plugin Imports"]
    else:
        step.update(command="sk doctor --report", exitCode=0 if passed else 1)
    return result


def _verify(files: dict[str, str], modes: dict[str, int]) -> bool:
    """Check managed regular files without following receipt links."""
    for name, digest in files.items():
        path = unlinked(Path.home(), name)
        try:
            info = path.stat()
            if not stat.S_ISREG(info.st_mode):
                return False
            if (
                os.name != "nt"
                and name in modes
                and info.st_mode & 0o777 != modes[name]
            ):
                return False
            with path.open("rb") as stream:
                if (
                    "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()
                    != digest
                ):
                    return False
        except (FileNotFoundError, NotADirectoryError):
            return False
    return True


def report(profile: Profile, *, hosts: list[str], yes: bool, as_json: bool) -> None:
    """Emit one observation per installed cell using a representative artifact.

    Args:
        profile: Validated selection and managed receipts.
        hosts: Optional host filter.
        yes: Disable human confirmation.
        as_json: Emit JSON instead of YAML.

    Raises:
        ValueError: If the installed product version cannot be established.
    """
    records = []
    products: dict[str, Document] = {}
    cells: dict[tuple[str, str, str, str], tuple[str, Document, bool]] = {}
    for package, record in sorted(profile.receipts.items()):
        for host in sorted(record.get("hosts", [])):
            if hosts and host not in hosts:
                continue
            for role in ("skill", *ROLE_DIRECTORIES):
                directory = role_directory(role=role, host=host)
                if not directory:
                    continue
                native = host in record
                claims = [
                    claim
                    for claim in record.get("configKeys", [])
                    if claim["host"] == host and f":{role}/" in claim["owner"]
                ]
                if native and host in local.ROOTS:
                    if role != "skill":
                        continue
                    directory = local.Adapter(host, record["scope"]).directory(package)
                elif native and role == "skill":
                    directory = envelope.directory(package) + "/skills"
                elif native and role == "integration":
                    directory = envelope.directory(package) + "/payloads"
                files = {
                    path: digest
                    for path, digest in record["paths"].items()
                    if path.startswith(directory + "/")
                }
                if files or claims:
                    mode = "native-plugin" if native else "user-explode"
                    cell = (host, role, record["scope"], mode)
                    passed = _verify(files, record.get("pathModes", {}))
                    for claim in claims:
                        try:
                            data = unlinked(Path.home(), claim["file"]).read_bytes()
                            value = Config(claim["file"], data, []).current(
                                claim["path"]
                            )
                            passed = passed and fingerprint(value) == claim["hash"]
                        except (OSError, ValueError):
                            passed = False
                    if native:
                        try:
                            if host in local.ROOTS:
                                receipts = {package: record}
                                local.Transition(receipts, receipts).inspect()
                            else:
                                state = plugin.State.read(profile.receipts)
                                plugin.Transition(state, state).inspect()
                                codex_host.verify(state.versions)
                        except (OSError, ValueError):
                            passed = False
                    # Prefer the first failing artifact to a passing representative.
                    if cell not in cells or (cells[cell][2] and not passed):
                        cells[cell] = (package, {**record, "mode": mode}, passed)
    for (host, role, _, _), (package, record, passed) in sorted(cells.items()):
        if host not in products:
            products[host] = product(host)
        identity = products[host]
        if not identity["version"]:
            raise ValueError(f"cannot determine {host} version for doctor --report")
        observed = "absent"
        if passed:
            confirmed = not yes and _confirmed(host, role, package)
            observed = "invoked" if confirmed else "discovered"
        records.append(_observation(identity, record, role, observed, date.today()))
    validate(records, "report")
    print(
        json.dumps(records, indent=2, sort_keys=True)
        if as_json
        else yaml.safe_dump(records).rstrip()
    )
