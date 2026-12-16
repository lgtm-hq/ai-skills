"""Extract the complete declarative surface without evaluating command text."""

import re
from typing import Any

EXECUTABLE = frozenset({"lifecycle", "integration"})
FIELDS = ("commands", "endpoints", "events", "secrets")
_ENV = re.compile(r"\${env:([A-Za-z_][A-Za-z0-9_]*)}")
_NPM = re.compile(r"(?:@[\w.-]+/)?[\w.-]+@\d+\.\d+\.\d+(?:-[\w.-]+)?(?:\+[\w.-]+)?")
_PYTHON = re.compile(r"[\w.-]+(?:\[[\w.,-]+\])?(?:==|@)\d+(?:\.\d+)*(?:[a-z]+\d+)?")
_IMAGE = re.compile(r"[^@\s]+@sha256:[0-9a-f]{64}")


def _pinned(tool: str, args: list[str]) -> bool:
    """Check only the launcher's own package operand, never later arguments.

    Args:
        tool: Executable basename.
        args: Remaining argv.

    Returns:
        Whether the invocation avoids an opaque shell or floating launcher.
    """
    if any(char.isspace() for char in tool):
        # A command supplied as one string is opaque. Never split or inspect it.
        return False
    if tool in {"env", "sudo", "nice", "nohup", "cmd", "powershell", "pwsh", "xargs"}:
        # Wrappers can choose another executable. Never infer the inner command.
        return False
    if tool in {"sh", "bash", "zsh", "dash", "ksh", "fish", "ash"}:
        return not any(
            arg == "--command" or re.fullmatch("-[a-zA-Z]*c[a-zA-Z]*", arg)
            for arg in args
        )
    if tool in {"npx", "bunx"}:
        operands = iter(args)
        explicit = False
        for arg in operands:
            if arg in {"-p", "--package"} or arg.startswith("--package="):
                package = arg.partition("=")[2] if "=" in arg else next(operands, "")
                if not _NPM.fullmatch(package):
                    return False
                explicit = True
            elif arg not in {"-y", "--yes", "--no-install", "--bun", "--"}:
                return not arg.startswith("-") and (
                    explicit or bool(_NPM.fullmatch(arg))
                )
        return explicit
    if tool == "uvx":
        if args[:1] == ["--python"]:
            args = args[2:]
        if args[:1] == ["--from"]:
            args = args[1:]
        return bool(args and _PYTHON.fullmatch(args[0].removeprefix("--from=")))
    if tool == "pipx" and "run" in args:
        args = args[args.index("run") + 1 :]
        if args[:1] == ["--spec"]:
            args = args[1:]
        return bool(args and "==" in args[0] and _PYTHON.fullmatch(args[0]))
    if tool == "docker" and "run" in args:
        args = args[args.index("run") + 1 :]
        operands = iter(args)
        for arg in operands:
            if arg in {
                "-e",
                "--env",
                "-v",
                "--volume",
                "--platform",
                "--name",
                "--network",
                "-p",
                "--publish",
            }:
                next(operands, None)
            elif arg not in {"--rm", "-i", "-it", "-t", "--interactive", "--tty"}:
                return bool(_IMAGE.fullmatch(arg))
        return False
    return True


def launchers(commands: list[list[str]]) -> list[dict[str, Any]]:
    """Collect unique launcher classifications in deterministic order.

    Args:
        commands: Exact argument vectors.

    Returns:
        Tool and pin pairs. One tool can have both pinned and floating uses.
    """
    pairs = set()
    for command, *args in commands:
        tool = (
            command.replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")
        )
        pairs.add((tool, _pinned(tool=tool, args=args)))
    return [{"tool": tool, "pinned": pinned} for tool, pinned in sorted(pairs)]


def _secrets(value: Any, names: set[str]) -> None:
    """Collect references and refuse literals without echoing any value.

    Args:
        value: JSON subtree.
        names: Accumulator of referenced variables.

    Raises:
        ValueError: For non-reference environment or header values.
    """
    if isinstance(value, dict):
        for key, child in value.items():
            if key in {"env", "headers"} and (
                not isinstance(child, dict)
                or any(
                    not isinstance(item, str) or not _ENV.fullmatch(item)
                    for item in child.values()
                )
            ):
                raise ValueError("env and headers require ${env:NAME} references")
            _secrets(value=child, names=names)
    elif isinstance(value, list):
        for child in value:
            _secrets(value=child, names=names)
    elif isinstance(value, str):
        names.update(_ENV.findall(value))


def extract_surface(*, role: str, data: dict[str, Any]) -> dict[str, Any]:
    """Normalize checked Claude hooks or MCP servers without shell splitting.

    Args:
        role: Executable semantic role.
        data: Declarative JSON payload.

    Returns:
        Canonical sets with argv order, whitespace and empty arguments preserved.

    Raises:
        ValueError: For ambiguous or malformed executable metadata.
    """
    names: set[str] = set()
    commands: set[tuple[str, ...]] = set()
    endpoints: set[str] = set()
    events: set[str] = set()
    if role == "lifecycle":
        for event, registrations in data["hooks"].items():
            events.add(event)
            for registration in registrations:
                for hook in registration["hooks"]:
                    _secrets(value=hook, names=names)
                    commands.add(("sh", "-c", hook["command"]))
    elif role == "integration":
        for server in data["mcpServers"].values():
            _secrets(value=server, names=names)
            if "command" in server:
                command, args = server["command"], server.get("args", [])
                if (
                    not isinstance(command, str)
                    or not command.strip()
                    or not isinstance(args, list)
                    or not all(isinstance(arg, str) for arg in args)
                ):
                    raise ValueError("MCP command and args must be strings")
                commands.add((command, *args))
            if "url" in server:
                url = server["url"]
                if not isinstance(url, str) or not url.strip():
                    raise ValueError("MCP endpoint must be a nonempty string")
                endpoints.add(url)
    else:
        raise ValueError("Expected an executable role")
    argv = [list(command) for command in sorted(commands)]
    return {
        "commands": argv,
        "endpoints": sorted(endpoints),
        "events": sorted(events),
        "secrets": sorted(names),
        "launchers": launchers(argv),
    }
