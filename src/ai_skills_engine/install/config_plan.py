"""Pure config planning for the TypeScript adapters over an isolated JSON pipe."""

import base64
import json
import sys
from pathlib import Path
from typing import Any

from ai_skills_engine.install.config_keys import Config, overrides
from ai_skills_engine.install.executable import loss, project, verified_entries


def plan(request: dict[str, Any]) -> dict[str, Any]:
    """Compute one guarded file edit over caller-supplied bytes, without file IO."""
    host = request["host"]
    package = request["package"]
    data = request["original"]
    edit = Config(
        request["file"],
        None if data is None else base64.b64decode(data, validate=True),
        request["claims"],
    )
    edit.incoming = {item["record"]["id"] for item in request["items"]}
    rules = overrides({"config": request["rules"]})
    notes = []
    for item in request["items"]:
        record = item["record"]
        tree = {
            name: (base64.b64decode(content, validate=True), mode)
            for name, content, mode in item["files"]
        }
        registrations = verified_entries(record, tree)
        if reason := loss(host, record["role"], registrations):
            notes.append(f"{record['id']}: {reason}")
            continue
        for registration in registrations:
            key, value = project(host, registration, Path(item["root"]))
            edit.put(
                host=host,
                package=package,
                owner=record["id"],
                hook=record["role"] == "lifecycle",
                key=key,
                value=value,
                rules=rules,
            )
    edit.retire({(owner, host) for owner in request["retire"]})
    result = edit.render()
    return {
        "text": result.decode() if result is not None else None,
        "claims": edit.claims,
        "notes": notes + edit.drift,
    }


if __name__ == "__main__":
    try:
        print(json.dumps(plan(json.load(sys.stdin))))
    except (TypeError, KeyError, ValueError) as error:
        print(json.dumps({"error": str(error)}))
