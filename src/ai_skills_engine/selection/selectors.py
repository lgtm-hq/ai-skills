"""Qualified selector resolution before destination aliases or deduplication."""

from collections.abc import Collection, Mapping

from ai_skills_engine.manifest.identity import matches, parse_id
from ai_skills_engine.manifest.migrations import migrate
from ai_skills_engine.selection.diagnostic import SelectionDiagnostic
from ai_skills_engine.selection.scope import SelectionScope


def resolve_selectors(
    *,
    scopes: tuple[SelectionScope, ...],
    capabilities: set[str],
    migrations: Mapping[str, str],
    identities: Collection[str],
) -> tuple[dict[str, str], dict[str, str], list[SelectionDiagnostic], set[str]]:
    """Resolve roots and vetoes within their declaration's pinned inventory.

    Args:
        scopes: Local-package and vendor selection declarations.
        capabilities: Capability IDs, excluding resources as selection roots.
        migrations: Explicit identity migrations.
        identities: Complete observed IDs, including resources and rejected IDs.

    Returns:
        Root reasons, exclude reasons, actionable selector errors, and the
        roots some include names by their exact ID, in any scope or order.
    """
    roots: dict[str, str] = {}
    excluded: dict[str, str] = {}
    findings: list[SelectionDiagnostic] = []
    named: set[str] = set()
    for scope in sorted(scopes, key=lambda item: item.location):
        known = (*identities, *scope.security_ids) if scope.security_ids else identities
        if scope.include is None:
            # A default never replaces a reason another scope already gave.
            for identity in scope.members:
                if identity in capabilities:
                    roots.setdefault(identity, "default include " + scope.location)
        for field, selectors in (
            ("include", scope.include),
            ("exclude", scope.exclude),
        ):
            for selector in sorted(selectors or ()):
                try:
                    parse_id(selector, selector=True)
                    target = migrate(
                        selector=selector, migrations=migrations, identities=known
                    )
                    found = [
                        identity
                        for identity in scope.members
                        if matches(selector=target, identity=identity)
                        and (field == "exclude" or identity in capabilities)
                    ]
                except ValueError as error:
                    findings.append(
                        SelectionDiagnostic(
                            code="selection.invalid-selector",
                            location=scope.location,
                            message=str(error),
                            chain=(),
                            fix=(
                                "Use a qualified capability, resource exclusion, "
                                "package "
                                "or publisher selector; repair cyclic migrations."
                            ),
                        )
                    )
                    continue
                if not found and not any(
                    matches(selector=target, identity=identity)
                    and (field == "exclude" or ":resource/" not in identity)
                    for identity in scope.security_ids
                ):
                    findings.append(
                        SelectionDiagnostic(
                            code="selection.selector-unmatched",
                            location=scope.location,
                            message=(
                                f"{field}: {selector} matches no pinned inventory item"
                            ),
                            chain=(),
                            fix=(
                                f"Update or remove {field}: {selector}, or declare an "
                                f"explicit identity migration."
                            ),
                        )
                    )
                destination = roots if field == "include" else excluded
                exact = field == "include" and exact_selector(selector)
                for identity in found:
                    # The first exact include also becomes the shown reason,
                    # over a default or broader one, whatever the order.
                    if identity not in destination or (exact and identity not in named):
                        destination[identity] = f"{field}: {selector}"
                    if exact:
                        named.add(identity)
    return roots, excluded, findings, named


def exact_selector(selector: str) -> bool:
    """Tell whether a selector names one capability rather than a group.

    Args:
        selector: Qualified selector as written.

    Returns:
        False for package and publisher selectors and globs.
    """
    return ":" in selector and not any(char in selector for char in "*?[")
