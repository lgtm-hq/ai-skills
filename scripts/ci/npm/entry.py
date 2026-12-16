#!/usr/bin/env python3
"""Run the installed engine from the adjacent, immutable dependency tree."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))


def main() -> int:
    """Load the selected engine only after setting up its isolated import path."""
    import argparse
    from importlib.metadata import version

    from ai_skills_engine.install import cli
    from ai_skills_engine.install.managed import maintenance
    from ai_skills_engine.install.plan import Command

    parser = argparse.ArgumentParser(
        prog="sk", description="Install verified AI skills"
    )
    parser.add_argument("--version", action="version", version=version("ai-skills"))
    parser.add_argument(
        "command", choices=["install", "update", "list", "remove", "doctor", "rollback"]
    )
    if len(sys.argv) < 2:
        parser.print_help()
        return 0
    args = parser.parse_args(sys.argv[1:2])
    rest = sys.argv[2:]
    if args.command in ("doctor", "rollback"):
        return maintenance(rest, doctor=args.command == "doctor")
    if args.command == "remove":
        return cli.remove_main(rest)
    if args.command == "list":
        return cli.run(Command.INSTALL, rest, listing=True)
    return cli.run(Command(args.command), rest)


if __name__ == "__main__":
    raise SystemExit(main())
