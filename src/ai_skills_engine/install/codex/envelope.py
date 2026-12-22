"""Generate local Codex envelopes using only the verified selection."""

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any

from ai_skills_engine.envelopes import Host, PackageEnvelope, plugin_envelopes, rules
from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.selectors import PACKAGE_ID

ROOT = ".ai-skills/marketplaces/codex/ai-skills"
MARKET = ROOT + "/.agents/plugins/marketplace.json"
MANIFEST = ".codex-plugin/plugin.json"
VERSION = re.compile(r"0\.0\.0-a[0-9a-f]{64}")


def plugin_name(package: str) -> str:
    """Map a verified package to an unambiguous single CLI argument."""
    if not PACKAGE_ID.fullmatch(package):
        raise InstallError("invalid Codex package name")
    return package.split("/")[1]


def directory(package: str) -> str:
    """Confine the entire source of a plugin to its own directory."""
    return f"{ROOT}/plugins/{plugin_name(package)}"


def _render(document: dict[str, Any]) -> bytes:
    """Use one canonical encoding for the two installed envelopes."""
    return (json.dumps(document, sort_keys=True, indent=2) + "\n").encode()


def plugin(package: str, digest: str, files: Mapping[str, str]) -> tuple[str, bytes]:
    """Invalidate the host snapshot on either artifact or selection changes.

    Args:
        package: Qualified root ID.
        digest: Verified artifact pin.
        files: Selected skill paths and content digests.

    Returns:
        Cache version and generated manifest bytes.
    """
    name = plugin_name(package)
    version = (
        "0.0.0-a" + hashlib.sha256(_render({"pin": digest, "files": files})).hexdigest()
    )
    metadata = PackageEnvelope(
        package=package,
        plugin=name,
        display_name=name,
        description=package,
        plugin_description=package,
        author=package.split("/")[0],
    )
    envelopes = plugin_envelopes(
        package=metadata,
        version=version,
        roles=[(package, "skill")],
        hosts=[Host.CODEX],
    )
    document = json.loads(envelopes[MANIFEST])
    if any(path.startswith(directory(package) + "/skills/") for path in files):
        document["skills"] = "./skills/"
    if directory(package) + "/.mcp.json" in files:
        document["mcpServers"] = "./.mcp.json"
    return version, _render(document)


def marketplace(names: list[str]) -> bytes:
    """List only locally generated trees, in deterministic plugin order."""
    if len(set(names)) != len(names):
        raise InstallError("Codex plugin name collision")
    policy = rules()["hosts"][Host.CODEX]["marketplace"]["policy"]
    return _render(
        {
            "name": "ai-skills",
            "plugins": [
                {
                    "name": name,
                    "source": {"source": "local", "path": f"./plugins/{name}"},
                    "policy": policy,
                }
                for name in sorted(names)
            ],
        }
    )
