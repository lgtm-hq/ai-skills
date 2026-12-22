"""Reconcile a publisher's declared inputs against both observed snapshots."""

import json
import stat
from pathlib import Path

from ai_skills_engine.atomic_write import atomic_write
from ai_skills_engine.inventory.capability import Capability
from ai_skills_engine.inventory.model import Inventory
from ai_skills_engine.inventory.resource_record import Resource
from ai_skills_engine.manifest.load import read_document
from ai_skills_engine.manifest.migrations import migrate
from ai_skills_engine.provenance.context import Context, origin_locator
from ai_skills_engine.provenance.ingest import INDEX, ingest
from ai_skills_engine.repin.drift import Drift
from ai_skills_engine.repin.renames import Migrations
from ai_skills_engine.repin.vendor_pin import VendorPin


def moves(before: Inventory, after: Inventory, pin: VendorPin) -> tuple[Drift, ...]:
    """Report stable IDs even when filters omit them from both built indexes."""

    def paths(inventory: Inventory) -> dict[str, str]:
        return {
            str(item.id): str(item.source_path)
            for item in inventory.capabilities
            if item.origin == origin_locator(pin.repo)
        }

    old, new = paths(before), paths(after)
    return tuple(
        Drift("upstream manifest", key, old[key], "upstream", (new[key],))
        for key in sorted(old.keys() & new.keys())
        if old[key] != new[key]
    )


def refresh_lineage(
    root: Path, pin: VendorPin, inventory: Inventory, migrations: Migrations
) -> bool:
    """Advance declared ancestry only for byte-identical, still-observed inputs.

    Never infer a rename from equal content. A changed input needs a new
    declaration from the author, otherwise the old publication is unavailable
    and the build fails closed.
    """
    if not pin.old_sha or pin.old_sha == pin.new_sha or not (root / INDEX).exists():
        return False
    publisher = read_document(root / "ai-skills.yaml")["publisher"]
    context = Context(
        origin=origin_locator(publisher.get("repo", publisher["id"])),
        rev=None,
        policy=None,
    )
    records = [
        json.loads(chain.to_json()) for chain in ingest(root=root, context=context)
    ]
    path = root / INDEX
    origin = origin_locator(pin.repo)
    inputs: tuple[Capability | Resource, ...] = (
        *inventory.capabilities,
        *inventory.resources,
    )
    observed = {
        str(item.id): item
        for item in inputs
        # A new upstream chain needs publisher review even for equal bytes.
        # Only advance direct, single-origin declarations automatically.
        if item.origin == origin
        and item.id.package.publisher == pin.publisher
        and len(item.lineage) == 1
        and len(item.lineage[0].lineage) == 1
        and item.lineage[0].lineage[0].rev == pin.new_sha
    }
    targets = {key: value for key, (value, _) in migrations.items()}
    changed = False
    for record in records:
        for hop in record["lineage"][:-1]:
            if (hop["origin"], hop["rev"]) != (origin, pin.old_sha):
                continue
            key = migrate(selector=hop["id"], migrations=targets, identities=observed)
            item = observed.get(key)
            if item is None or hop["treeDigest"] != "sha256:" + item.tree_digest:
                raise ValueError(f"Refresh {INDEX} for changed input {hop['id']}")
            if key != hop["id"]:
                hop["renamedFrom"] = hop["id"]
            hop.update(id=key, path=str(item.source_path), rev=pin.new_sha)
            changed = True
    if changed:
        atomic_write(
            path=path,
            mode=stat.S_IMODE(path.stat().st_mode),
            data=(json.dumps(records, indent=2, sort_keys=True) + "\n").encode(),
        )
    return changed
