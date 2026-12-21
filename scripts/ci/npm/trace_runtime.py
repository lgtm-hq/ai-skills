#!/usr/bin/env python3
"""Trace the staged engine with both the full and the trimmed interpreter."""

import sys
from importlib import import_module
from pathlib import Path


def main() -> None:
    """Exercise all engine modules and lazy HTTPS imports in isolated mode."""
    library = Path.cwd() / "engine/lib"
    sys.path.insert(0, str(library))
    for path in sorted((library / "ai_skills_engine").rglob("*.py")):
        parts = path.relative_to(library).with_suffix("").parts
        # nosemgrep: non-literal-import - private build tree, no user input
        import_module(".".join(parts[:-1] if path.stem == "__init__" else parts))
    import_module("ssl")
    import_module("http.client")
    import_module("encodings.idna")
    import_module("_strptime")
    for name in sorted(sys.modules):
        if name.partition(".")[0] in sys.stdlib_module_names:
            print(name)


if __name__ == "__main__":
    main()
