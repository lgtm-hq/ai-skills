"""Content identity shared by artifact assembly and offline verification."""

import hashlib
import json
from collections.abc import Iterable, Mapping


def tree_hash(triples: Iterable[tuple[str, str, int]]) -> str:
    """Hash sorted relative path, hex digest and canonical mode triples."""
    return hashlib.sha256(
        json.dumps(list(triples), separators=(",", ":")).encode()
    ).hexdigest()


def files_digest(files: Mapping[str, tuple[bytes, int]]) -> str:
    """Compute the qualified digest of a complete delivered capability."""
    return "sha256:" + tree_hash(
        (path, hashlib.sha256(data).hexdigest(), mode)
        for path, (data, mode) in sorted(files.items())
    )
