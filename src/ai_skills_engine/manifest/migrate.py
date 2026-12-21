"""One-shot migration of this repository's legacy author registries."""

import re
from pathlib import Path
from typing import Any

from ai_skills_engine.manifest.edit import dump_document
from ai_skills_engine.manifest.layout import encode_template
from ai_skills_engine.manifest.load import read_document
from ai_skills_engine.manifest.validate import validate_document
from ai_skills_engine.registry.registry import load_registry


def vendor_declaration(raw: dict[str, Any]) -> dict[str, Any]:
    """Move all legacy discovery/slice fields into consumer-owned mapping.

    Args:
        raw: Validated legacy vendor, including all optional slice fields.

    Returns:
        Manifest vendor with stable writer ordering for readable diffs.
    """
    return {
        **{
            key: value
            for key, value in raw.items()
            if key not in {"skillRoots", "plugins"}
        },
        "mapping": {
            "skillRoots": raw["skillRoots"],
            **({"packages": raw["plugins"]} if "plugins" in raw else {}),
        },
    }


def migrate(repo_root: Path, *, publisher: str | None = None) -> Path:
    """Create the authoritative manifest without modifying legacy files.

    Args:
        repo_root: Repository containing both legacy registries.
        publisher: Publisher slug for an external repository.

    Returns:
        Newly written manifest path.

    Raises:
        ValueError: If input is invalid or the manifest already exists.
    """
    destination = repo_root / "ai-skills.yaml"
    if destination.exists() or destination.is_symlink():
        raise ValueError("ai-skills.yaml already exists; migration is one-shot")
    bundles = read_document(repo_root / "bundles.yaml")
    vendors = read_document(repo_root / "vendors.yaml")
    load_registry(registry_path=repo_root / "vendors.yaml")
    if not isinstance(bundles.get("groups"), dict):
        raise TypeError("bundles.yaml needs a groups mapping")
    for key, group in bundles["groups"].items():
        if not isinstance(group, dict) or not isinstance(group.get("skills"), list):
            raise TypeError(f"bundles.yaml: invalid skills in group {key!r}")
    aliases = [
        {
            "capability": f"{vendor['id']}/{plugin['id']}:skill/{skill}",
            "action": "rename",
            "name": name,
        }
        for vendor in vendors["vendors"]
        for plugin in vendor.get("plugins", [])
        for skill, name in plugin.get("renameSkills", {}).items()
    ]
    packages: list[dict[str, Any]] = []
    for key, group in bundles["groups"].items():
        package = {
            field: value
            for field, value in group.items()
            if field in {"id", "name", "description"}
        }
        package["capabilities"] = [
            {"id": name, "path": f"skills/{name}"} for name in group["skills"]
        ]
        package["x-legacy-group"] = key
        extras = {
            field: value
            for field, value in group.items()
            if field not in {"id", "name", "description", "skills"}
        }
        if extras:
            package["x-legacy-fields"] = extras
        packages.append(package)
    if "ungrouped" in bundles:
        packages.append(
            {
                "id": "other",
                "capabilities": [
                    {"id": name, "path": f"skills/{name}"}
                    for name in bundles["ungrouped"]
                ],
                "x-legacy-ungrouped": True,
            }
        )
    data = {
        "apiVersion": "ai-skills.dev/v1",
        "publisher": (
            {"id": "lgtm-hq", "repo": "lgtm-hq/ai-skills"}
            if publisher is None
            else {"id": re.sub("[^a-z0-9]+", "-", publisher.lower()).strip("-")}
        ),
        **({"overrides": {"collisions": aliases}} if aliases else {}),
        "packages": packages,
        "vendors": [vendor_declaration(raw) for raw in vendors["vendors"]],
        "exports": [
            package["id"]
            for package in packages
            if not package.get("x-legacy-ungrouped")
        ]
        + [
            f"{vendor['id']}/{package['id']}"
            for vendor in vendors["vendors"]
            for package in vendor.get("plugins", [])
        ],
        "x-legacy-fields": {
            key: value
            for key, value in bundles.items()
            if key not in {"groups", "ungrouped"}
        },
        "x-legacy-format": {
            name: encode_template((repo_root / name).read_bytes())
            for name in ("bundles.yaml", "vendors.yaml")
        },
    }
    findings = validate_document(data)
    if findings:
        raise ValueError(f"Cannot migrate invalid declarations: {findings}")
    rendered = dump_document(data)
    with destination.open("x", encoding="utf-8") as output:
        output.write(rendered)
    return destination
