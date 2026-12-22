"""Isolate all publishers and their shared offline cache per test."""

from pathlib import Path

import pytest
from slice_b import offline, relay


@pytest.fixture(autouse=True)
def no_network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Block sockets and permit only local Git file transport."""
    offline(tmp_path, monkeypatch)


@pytest.fixture
def published(tmp_path: Path) -> Path:
    """Provide the relay locked at the first upstream commit."""
    publisher: Path = relay(tmp_path)
    return publisher
