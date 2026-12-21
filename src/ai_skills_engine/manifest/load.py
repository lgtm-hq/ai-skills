"""Duplicate-key-safe loading and the offline vendor authority boundary."""

import json
import re
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode
from yaml.tokens import ScalarToken

from ai_skills_engine.manifest.codec import decode
from ai_skills_engine.manifest.diagnostic import Diagnostic
from ai_skills_engine.manifest.model import Manifest
from ai_skills_engine.manifest.scalars import ambiguous_vendor_scalars
from ai_skills_engine.registry.registry import load_unique_yaml_text


def _publication_packages(document: dict[str, Any]) -> set[str]:
    """Read publication package names without importing vendor authority.

    Args:
        document: Structurally validated vendor manifest.

    Returns:
        Own packages and explicitly qualified re-exports.
    """
    return {
        f"{document['publisher']['id']}/{item['id']}"
        for item in document.get("packages", [])
    } | {value for value in document.get("exports", []) if "/" in value}


def _check_sha_sources(*, text: str, path: Path) -> None:
    """Check SHA source bytes before YAML decoding erases escapes and aliases.

    Args:
        text: Unmodified YAML source.
        path: Source path for actionable errors.

    Raises:
        ValueError: If a vendor SHA is not a directly replaceable scalar.
    """
    try:
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError as error:
        raise ValueError(f"invalid YAML in {path}: {error}") from error

    def fields(node: Node | None) -> dict[str, Node]:
        """Read structural keys without constructing values or interpreting tags."""
        if not isinstance(node, MappingNode):
            return {}
        return {
            key.value: value for key, value in node.value if isinstance(key, ScalarNode)
        }

    vendors = fields(root).get("vendors")
    if not isinstance(vendors, SequenceNode):
        return
    for index, vendor in enumerate(vendors.value):
        record = fields(vendor)
        sha = record.get("sha")
        if sha is None:
            continue  # The schema owns required fields and other structure.
        raw = text[sha.start_mark.index : sha.end_mark.index]
        identity = record.get("id")
        alias = identity.value if isinstance(identity, ScalarNode) else "unknown"
        if re.fullmatch(r"[0-9]{40}", raw) and not isinstance(yaml.safe_load(raw), str):
            raise ValueError(
                f"{path}: schema /vendors/{index}/sha (vendor {alias}): a "
                "decimal-only SHA is read as a number; quote it: "
                f'sha: "{raw}"'
            )
        if re.fullmatch(r"[0-9a-f]{40}|'[0-9a-f]{40}'|\"[0-9a-f]{40}\"", raw):
            continue
        raise ValueError(
            f"{path}: schema /vendors/{index}/sha (vendor {alias}): SHA must be a "
            "direct, unescaped 40-hex scalar, plain or ordinary single/double "
            "quoted; no escape sequences, folded/block scalars, anchors, aliases "
            "or tags (required for native Renovate SHA updates)"
        )
    for index, field, node in ambiguous_vendor_scalars(text=text, root=root):
        raise ValueError(
            f"{path}: schema /vendors/{index}/{field}: unquoted {field} is read "
            "differently by PyYAML and Renovate; use "
            f"{field}: {json.dumps(node.value)} (quote the value to preserve "
            "the same string before compatibility publication)"
        )


def read_document(path: Path) -> dict[str, Any]:
    """Load a manifest mapping using the existing duplicate-key-safe loader.

    Args:
        path: Manifest path; no vendor code is imported or executed.

    Returns:
        Parsed mapping.

    Raises:
        ValueError: On malformed YAML, duplicate keys or a non-mapping root.
    """
    text = path.read_text(encoding="utf-8")
    _check_sha_sources(text=text, path=path)
    data = load_unique_yaml_text(text=text, source=str(path))
    # PyYAML accepts an unseparated comment after a quoted scalar. Enforce
    # YAML's lexical boundary for this document before validation. Opaque
    # ``x-legacy-format`` template bytes are stored, not linted, here.
    for token in yaml.scan(text):
        if (
            isinstance(token, ScalarToken)
            and token.style in {"'", '"'}
            and text[token.end_mark.index : token.end_mark.index + 1] == "#"
        ):
            raise ValueError(
                f"{path}: comments after quoted scalars require whitespace "
                f"at line {token.end_mark.line + 1}"
            )
    if not isinstance(data, dict):
        raise TypeError(f"{path}: manifest must be a mapping")
    return cast(dict[str, Any], data)


def format_diagnostics(items: list[Diagnostic]) -> str:
    """Render diagnostics as ``code location: message`` lines.

    Args:
        items: Diagnostics to report.

    Returns:
        One line per diagnostic, never Python reprs.
    """
    return "\n".join(f"{item.code} {item.location}: {item.message}" for item in items)


def load_manifest(path: Path) -> Manifest:
    """Validate a declaration before creating its frozen typed model.

    Args:
        path: Local manifest file.

    Returns:
        Validated manifest.

    Raises:
        ValueError: On structural or semantic diagnostics.
    """
    from ai_skills_engine.manifest.validate import validate_document

    data = read_document(path)
    errors = validate_document(data)
    if errors:
        raise ValueError(format_diagnostics(errors))
    return cast(Manifest, decode(data, Manifest))


def retired_repos(document: Mapping[str, Any]) -> frozenset[str]:
    """Return repository identities withdrawn by the final consumer.

    Args:
        document: Consumer manifest, independent of any vendor policy.

    Returns:
        Case-insensitive repository names, regardless of alias or revision.

    Raises:
        ValueError: If a raw consumer manifest has invalid retirement records.
    """
    from ai_skills_engine.manifest.validate import validate_document

    if "retiredVendors" not in document:
        return frozenset()
    errors = [item for item in validate_document(document) if item.code == "schema"]
    if errors:
        raise ValueError(format_diagnostics(errors))
    return frozenset(row["repo"].casefold() for row in document["retiredVendors"])


def check_retired(*, retired: frozenset[str], repo: str, alias: str) -> None:
    """Reject a retired source before acquiring or publishing it.

    Args:
        retired: Repositories withdrawn by the final consumer.
        repo: Repository named by this pin.
        alias: Import alias for diagnostics.

    Raises:
        ValueError: If the repository is retired.
    """
    if repo.casefold() in retired:
        raise ValueError(f"Vendor policy forbids importing retired {repo} as {alias}")


def reject_vendor_trust(document: Mapping[str, Any]) -> None:
    """Reject self-authorization before stripping other upstream policy.

    Args:
        document: Vendor manifest.

    Raises:
        ValueError: When a vendor declares a trust block.
    """
    policy = document.get("policy")
    if "trust" in document or isinstance(policy, dict) and "trust" in policy:
        raise ValueError("Invalid vendor manifest: trust is consumer-only")


def load_consumer(
    path: Path,
    *,
    vendor_roots: Mapping[str, Path] | None = None,
    ignore_authority: bool = False,
) -> tuple[Manifest, Mapping[str, Manifest], tuple[Diagnostic, ...]]:
    """Validate consumer and explicitly supplied offline vendor declarations.

    Vendor policy, overrides and extensions are diagnostic-only and are removed
    from imported models. Nothing is merged into the consumer's policy. Roots
    are explicit local inputs; loading never fetches or executes vendor content.

    Args:
        path: Consumer declaration.
        vendor_roots: Consumer vendor ID to locally available repository root.
        ignore_authority: Strip current publisher authority during recursive imports.

    Returns:
        Consumer, sanitized imports keyed by consumer alias, and diagnostics.

    Raises:
        ValueError: If consumer or vendor validation fails.
    """
    from ai_skills_engine.manifest.validate import validate_document

    data = read_document(path)
    if ignore_authority:
        reject_vendor_trust(data)
        data = {
            key: value
            for key, value in data.items()
            if key not in {"policy", "overrides"} and not key.startswith("x-")
        }
    structural = [item for item in validate_document(data) if item.code == "schema"]
    if structural:
        raise ValueError(format_diagnostics(structural))
    imported: dict[str, Manifest] = {}
    diagnostics: list[Diagnostic] = []
    for vendor in data.get("vendors", []):
        alias = vendor["id"]
        root = (vendor_roots or {}).get(alias)
        if root is None or not (root / "ai-skills.yaml").is_file():
            continue
        document = read_document(root / "ai-skills.yaml")
        reject_vendor_trust(document)
        for key in tuple(document):
            if key in {"policy", "overrides"} or key.startswith("x-"):
                diagnostics.append(
                    Diagnostic(
                        "vendor-authority-ignored",
                        f"/vendors/{alias}/{key}",
                        "Vendor policy and trust-related declarations "
                        "are ignored by the consumer",
                        warning=True,
                    )
                )
                document.pop(key)
        structural = [
            item for item in validate_document(document) if item.code == "schema"
        ]
        if structural:
            raise ValueError(
                f"Invalid vendor manifest {alias}:\n{format_diagnostics(structural)}"
            )
        nested_packages: dict[str, set[str]] = {}
        for nested in document.get("vendors", []):
            nested_root = (vendor_roots or {}).get(alias + "/" + nested["id"])
            if nested_root and (nested_root / "ai-skills.yaml").is_file():
                from ai_skills_engine.inventory.payload import source_path

                source_path(root=nested_root, relative="ai-skills.yaml")
                nested_document = read_document(nested_root / "ai-skills.yaml")
                reject_vendor_trust(nested_document)
                nested_document = {
                    key: value
                    for key, value in nested_document.items()
                    if key not in {"policy", "overrides"} and not key.startswith("x-")
                }
                if any(
                    item.code == "schema" for item in validate_document(nested_document)
                ):
                    raise ValueError(f"Invalid nested vendor manifest {nested['id']}")
                nested_packages[nested["id"]] = _publication_packages(nested_document)
        findings = validate_document(document, imported_packages=nested_packages)
        if document.get("vendors"):
            # Recursive inventory validates re-exports against the actual pins.
            # Offline missing nested inputs must retain provenance diagnostics.
            diagnostics.extend(
                item for item in findings if item.code == "dangling-export"
            )
            findings = [item for item in findings if item.code != "dangling-export"]
        if findings:
            raise ValueError(
                f"Invalid vendor manifest {alias}:\n{format_diagnostics(findings)}"
            )
        imported[alias] = replace(
            cast(Manifest, decode(document, Manifest)),
            policy=None,
            overrides=None,
        )
    diagnostics.extend(
        validate_document(
            data,
            imported_packages={
                alias: {
                    *[
                        f"{manifest.publisher.id}/{package.id}"
                        for package in manifest.packages
                    ],
                    *[value for value in manifest.exports if "/" in value],
                }
                for alias, manifest in imported.items()
            },
        )
    )
    return cast(Manifest, decode(data, Manifest)), imported, tuple(diagnostics)
