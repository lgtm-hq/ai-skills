"""Plan changes to shared host files using capability-level ownership."""

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator

from ai_skills_engine.install.config_text import (
    Neighbours,
    edit_table,
    fingerprint,
    parse,
    splice,
)
from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.registry.registry import load_unique_yaml_text

type Record = dict[str, Any]


def overrides(value: object) -> list[Record]:
    """Validate persisted config decisions and reject ambiguous answers."""
    schema = json.loads(
        (Path(__file__).parents[1] / "manifest/ai-skills.v1.schema.json").read_bytes()
    )["$defs"]["overrides"]["properties"]["config"]
    if (
        not isinstance(value, dict)
        or set(value) - {"config"}
        or not Draft202012Validator(schema).is_valid(value.get("config", []))
    ):
        raise InstallError("invalid overrides.config")
    rules: list[Record] = value.get("config", [])
    if len(
        {(rule["capability"], fingerprint(rule["target"])) for rule in rules}
    ) != len(rules):
        raise InstallError("duplicate overrides.config decision")
    return rules


def decisions(root: Path, profile: tuple[Record, ...]) -> list[Record]:
    """Resolve consumer manifest and profile rules without consulting the vendor."""
    path = root / "ai-skills.yaml"
    if not path.exists():
        return list(profile)
    document = load_unique_yaml_text(
        text=path.read_text(encoding="utf-8"), source=str(path)
    )
    if not isinstance(document, dict):
        raise InstallError("invalid manifest")
    declarations = document.get("overrides", {})
    if not isinstance(declarations, dict) or not isinstance(
        declarations.get("config", []), list
    ):
        raise InstallError("invalid overrides.config")
    return overrides({"config": [*profile, *declarations.get("config", [])]})


def _conflict(target: Record, owner: str) -> InstallError:
    """Give unattended consumers an explicit, safe resolution to persist."""
    rule = {"target": target, "capability": owner, "resolution": "keep-existing"}
    return InstallError(
        "config conflict; add to selection.yaml:\n"
        + yaml.safe_dump({"overrides": {"config": [rule]}}, sort_keys=False)
    )


@dataclass
class Config:
    """One file image, with exclusively owned keys and shared structural parents."""

    name: str
    original: bytes | None
    claims: list[Record]
    text: str = field(init=False)
    created: set[str] = field(init=False)
    wanted: dict[tuple[str, ...], set[str]] = field(default_factory=dict)
    updating: set[str] = field(default_factory=set)
    drift: list[str] = field(default_factory=list)
    undo: list[Record] = field(default_factory=list)
    incoming: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        """Recover exactly the parent containers this installer created."""
        self.created = {name for claim in self.claims for name in claim["created"]}
        self.text = (
            self.original.decode()
            if self.original is not None
            else ("" if self.toml else "{}")
        )
        if self.original is None:
            self.created.add("")

    @property
    def toml(self) -> bool:
        """Select the Codex document format."""
        return self.name.endswith(".toml")

    @property
    def data(self) -> Record:
        """Read the current document and validate every intermediate edit."""
        return parse(self.text, toml=self.toml)

    def current(self, path: list[str]) -> Any:
        """Resolve a key or event fingerprint without trusting array positions."""
        data = self.data
        if path == ["version"]:
            if "version" in data and data["version"] is None:
                raise InstallError("config conflict: null version")
            return data.get("version")
        group = data.get(path[0], {})
        if not isinstance(group, dict):
            raise InstallError("invalid config namespace")
        if len(path) == 2:
            if path[1] in group and group[path[1]] is None:
                raise InstallError("config conflict: null entry")
            return group.get(path[1])
        array = group.get(path[1], [])
        if not isinstance(array, list):
            raise InstallError("invalid hook registrations")
        matches = [entry for entry in array if fingerprint(entry) == path[2]]
        if len(matches) > 1:
            raise InstallError("config drift: duplicate hook")
        return matches[0] if matches else None

    def _edit(
        self, path: list[str], value: Any, position: int | Neighbours | None = None
    ) -> None:
        """Apply one guarded change and verify it by reading the resulting key."""
        before = self.current(path)
        previous: int | Neighbours | None = None
        if path == ["version"]:
            self.text = splice(self.text, path, value)
        elif self.toml:
            self.text, previous = edit_table(
                self.text,
                path[1],
                before,
                value,
                position if isinstance(position, dict) else None,
            )
        else:
            data = self.data
            if value is not None:
                if path[0] not in data:
                    self.created.add(path[0])
                if len(path) == 3 and path[1] not in data.get("hooks", {}):
                    self.created.add("hooks." + path[1])
            if before is not None:
                group = data[path[0]]
                previous = (
                    [fingerprint(entry) for entry in group[path[1]]].index(path[2])
                    if len(path) == 3
                    else list(group).index(path[1])
                )
            self.text = splice(
                self.text,
                path,
                value,
                hook=len(path) == 3,
                position=position if isinstance(position, int) else 0,
            )
            if value is None:
                for n in range(len(path) - 1, 0, -1):
                    prefix = path[:n]
                    label = ".".join(prefix)
                    if label in self.created:
                        data = self.data
                        for key in prefix:
                            data = data[key]
                        if data in ([], {}):
                            self.text = splice(self.text, prefix, None)
                            self.created.remove(label)
        if self.current(path) != value:
            raise InstallError("config verification failed")
        self.undo.append(
            {
                "path": path,
                "before": before,
                "position": previous,
                "after": fingerprint(value) if value is not None else None,
            }
        )

    def put(
        self,
        *,
        host: str,
        owner: str,
        package: str,
        key: str,
        value: Record,
        hook: bool,
        rules: list[Record],
    ) -> None:
        """Apply one replayable decision. Unowned content is never replaced."""
        target = {"host": host, "kind": "hook" if hook else "mcp-server", "key": key}
        rule = next(
            (r for r in rules if r["target"] == target and r["capability"] == owner), {}
        )
        action = rule.get("resolution")
        if action == "rename":
            if hook:
                raise InstallError("cannot rename a hook event")
            key = rule["alias"]
        path = (
            ["hooks", key, fingerprint(value)]
            if hook
            else ["mcp_servers" if self.toml else "mcpServers", key]
        )
        current = self.current(path)
        owners = [c for c in self.claims if c["path"] == path]
        old = owners[0] if owners else None
        if any(
            c["hash"] != owners[0]["hash"] or c["owner"] != owners[0]["owner"]
            for c in owners
        ):
            raise InstallError(f"conflicting receipts: {self.name} {key}")
        if action == "keep-existing":
            if (
                old
                and old["owner"] == owner
                and current is not None
                and old["hash"] == fingerprint(current)
            ):
                self.wanted.setdefault(tuple(path), set()).add(package)
            return
        if hook and any(
            claim["owner"] == owner and self.current(claim["path"]) is None
            for claim in self.claims
        ):
            raise InstallError(f"config drift: {self.name} {key}")
        if old and (current is None or old["hash"] != fingerprint(current)):
            raise InstallError(f"config drift: {self.name} {key}")
        # A persisted takeover must also win when both owners are selected on
        # update, regardless of iteration order. Never suppress a foreign key.
        if (
            old
            and not hook
            and not action
            and any(
                r["target"] == target
                and r["resolution"] == "replace-owned"
                and r["capability"] != owner
                and (
                    old["owner"] == r["capability"]
                    or (old["owner"] == owner and r["capability"] in self.incoming)
                )
                for r in rules
            )
        ):
            return
        if current is not None and (
            not old or (old["owner"] != owner and action != "replace-owned")
        ):
            raise _conflict(target, owner)
        # Multiple selected archives can carry the same dependency. Each
        # package holds a claim, but the host receives one registration.
        chosen = self.wanted.get(tuple(path), set())
        if chosen and (not old or old["owner"] != owner or current != value):
            raise _conflict(target, owner)
        if (
            old
            and old["owner"] == owner
            and current != value
            and any(
                c["package"] != package and c["package"] not in self.updating
                for c in owners
            )
        ):
            raise _conflict(target, owner)
        if hook and host == "cursor":
            if "version" not in self.data:
                self._edit(["version"], 1)
                self.created.add("version")
            elif type(self.data["version"]) is not int or self.data["version"] != 1:
                raise InstallError("unsupported Cursor hooks version")
        self.wanted.setdefault(tuple(path), set()).add(package)
        for existing in owners:
            if (
                existing["package"] == package
                or existing["owner"] != owner
                or current != value
            ):
                self.claims.remove(existing)
        if current != value:
            self._edit(path, value)
        self.claims.append(
            {
                "file": self.name,
                "path": path,
                "owner": owner,
                "host": host,
                "package": package,
                "hash": fingerprint(value),
                "previousHash": (
                    old["previousHash"]
                    if old and current == value and old["owner"] == owner
                    else (fingerprint(current) if current is not None else None)
                ),
            }
        )

    def journal(self, mode: int) -> Record:
        """Share the exact key-level inverse with both transaction runners."""
        return {"keys": self.undo, "created": sorted(self.created), "beforeMode": mode}

    def restore(self, record: Record, *, partial: bool) -> None:
        """Apply inverses in reverse order against the current document."""
        self.created = set(record["created"])
        for key in reversed(record["keys"]):
            self.guarded_edit(
                key["path"],
                key["after"],
                key["before"],
                partial=partial,
                position=key.get("position"),
            )

    def guarded_edit(
        self,
        path: list[str],
        expected: str | None,
        value: Any,
        *,
        partial: bool = False,
        position: int | Neighbours | None = None,
    ) -> None:
        """Undo one claim only if the installed value still matches its receipt."""
        before, created = self.text, self.created.copy()
        try:
            current = self.current(path)
            digest = fingerprint(current) if current is not None else None
            if partial and digest == (
                fingerprint(value) if value is not None else None
            ):
                return
            if digest != expected:
                raise InstallError("config drift")
            # Keep version for edited hooks or additions to a hooks namespace
            # we created. A pre-existing namespace already worked without it.
            if (
                path == ["version"]
                and value is None
                and self.data.get("hooks")
                and ("hooks" in self.created or self.drift)
            ):
                return
            self._edit(path, value, position)
        except (ValueError, TypeError):
            self.text, self.created = before, created
            key = path[1] if len(path) > 1 else path[0]
            self.drift.append(f"config drift: {self.name} {key}")

    def retire(self, selected: set[tuple[str, str]]) -> None:
        """Forget only selected claims, preserving and reporting drift."""
        for claim in self.claims.copy():
            path = claim["path"]
            if (claim["package"], claim["host"]) not in selected or claim[
                "package"
            ] in self.wanted.get(tuple(path), set()):
                continue
            if any(
                other is not claim and other["path"] == path for other in self.claims
            ):
                self.claims.remove(claim)
                continue
            self.guarded_edit(path, claim["hash"], None)
            self.claims.remove(claim)
        if not self.claims and "version" in self.created:
            self.guarded_edit(["version"], fingerprint(1), None)
        for claim in self.claims:
            claim["created"] = sorted(self.created)

    def render(self) -> bytes | None:
        """Delete a created file only if no foreign bytes remain."""
        if "" in self.created and self.text == ("" if self.toml else "{}"):
            return None
        return self.text.encode()
