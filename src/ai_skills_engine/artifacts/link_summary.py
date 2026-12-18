"""Render the vendor link sections of a built artifact index for a CI summary.

Usage:
    uv run python -m ai_skills_engine.artifacts.link_summary dist/artifacts/index.json
"""

import argparse
import json
import sys
from pathlib import Path

from ai_skills_engine.artifacts.upstream_links import (
    link_records,
    render_link_sections,
)


def render(index_path: Path) -> str:
    """Render "Rewritten links" and "Dead upstream links" for one catalog index.

    Args:
        index_path: Catalog ``index.json`` written by ``build``.

    Returns:
        Markdown with a heading, ending with a newline.
    """
    index = json.loads(index_path.read_text(encoding="utf-8"))
    lines = ["## Vendor links (ADR 0012)", ""]
    lines.extend(render_link_sections(link_records(index)))
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    """Print the link sections of an artifact index.

    Args:
        argv: Command arguments.

    Returns:
        Zero on success; one when the index cannot be read.
    """
    parser = argparse.ArgumentParser(
        prog="python -m ai_skills_engine.artifacts.link_summary",
        description=__doc__,
    )
    parser.add_argument("index", type=Path, help="Catalog index.json")
    args = parser.parse_args(argv)
    try:
        sys.stdout.write(render(args.index))
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"link-summary: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
