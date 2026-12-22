"""Extract the complete declarative surface without evaluating command text."""

import re
from typing import Any

EXECUTABLE = frozenset({"lifecycle", "integration"})
FIELDS = ("commands", "endpoints", "events", "secrets")
_ENV = re.compile(r"\${env:([A-Za-z_][A-Za-z0-9_]*)}")
# Mirror these rules in lib/trust/launchers.ts. Both use the same golden argv cases.
_NPM = re.compile(
    r"(?:@[\w.-]+/)?[\w.-]+@\d+\.\d+\.\d+(?:-[\w.-]+)?(?:\+[\w.-]+)?", re.ASCII
)
_PYTHON = re.compile(
    r"[\w.-]+(?:\[[\w.,-]+\])?(?:==|@)\d+(?:\.\d+)*(?:[a-z]+\d+)?", re.ASCII
)
_IMAGE = re.compile(r"[^@\s-][^@\s]*@sha256:[0-9a-f]{64}")
_SHELLS = frozenset(
    ["sh", "bash", "zsh", "dash", "ksh", "fish", "ash", "csh", "tcsh", "mksh"]
)
_WRAPPERS = frozenset(
    [
        "env",
        "sudo",
        "nice",
        "nohup",
        "cmd",
        "powershell",
        "pwsh",
        "xargs",
        "timeout",
        "time",
        "exec",
        "busybox",
        "doas",
        "setsid",
        "chroot",
        "runuser",
        "su",
        "eval",
        "command",
        "start",
        "docker-compose",
    ]
)
_ALIASES = {"bun": {"x"}, "npm": {"exec", "x"}, "pnpm": {"dlx"}, "yarn": {"dlx"}}
_LAUNCHERS = frozenset(
    {"npx", "bunx", "uvx", "uv", "pipx", "docker", "podman", *_ALIASES}
)
_NESTED = _SHELLS | _WRAPPERS | _LAUNCHERS
_UNSAFE = {"--with", "--index-url", "--extra-index-url", "--registry", "--pip-args"}


def _tool(command: str) -> str:
    """Normalize executable paths without splitting command text."""
    name = command.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return re.sub(r"\.(?:exe|cmd|bat)\Z", "", name)


def _npm_pin(args: list[str]) -> bool:
    """Require an exact package and reject unknown options even after a pin."""
    operands = iter(args)
    explicit = False
    for arg in operands:
        if arg in {"-p", "--package"} or arg.startswith("--package="):
            package = arg.partition("=")[2] if "=" in arg else next(operands, "")
            if package.startswith("-") or not _NPM.fullmatch(package):
                return False
            explicit = True
        elif arg not in {"-y", "--yes", "--no-install", "--bun", "--"}:
            return (
                not arg.startswith("-")
                and (explicit or bool(_NPM.fullmatch(arg)))
                and not any(item.startswith("-") for item in operands)
            )
    # An explicit package without a command may open an interactive shell.
    return False


def _python_pin(args: list[str], *, pipx: bool) -> bool:
    """Accept only a pinned spec followed by plain operands."""
    if not pipx and args[:1] == ["--python"]:
        if len(args) < 3 or args[1].startswith("-"):
            return False
        args = args[2:]
    option = "--spec" if pipx else "--from"
    if args[:1] == [option]:
        args = args[1:]
    if not args:
        return False
    package = args[0].removeprefix(option + "=")
    return (
        not package.startswith("-")
        and bool(_PYTHON.fullmatch(package))
        and (not pipx or "==" in package)
        and not any(item.startswith("-") for item in args[1:])
    )


def _image_pin(args: list[str]) -> bool:
    """Consume only known run options before the image digest."""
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
            if next(operands, "-").startswith("-"):
                return False
        elif arg not in {"--rm", "-i", "-it", "-t", "--interactive", "--tty"}:
            return bool(_IMAGE.fullmatch(arg)) and not any(
                item.startswith("-") for item in operands
            )
    return False


def _pinned(command: str, args: list[str]) -> bool:
    """Classify exact argv without trying to interpret an inner command."""
    tool = _tool(command)
    if not tool or any(char.isspace() for char in command) or tool in _WRAPPERS:
        return False
    operands = args[1:] if tool == "npm" and args[:1] == ["exec"] else args
    if any(_tool(arg) in _NESTED for arg in operands):
        return False
    if tool in _SHELLS:
        return not any(
            arg.partition("=")[0] == "--command"
            or re.match("-[a-zA-Z]*c", arg)
            or (
                tool == "fish"
                and (arg.startswith("--init-command") or re.match("-[a-zA-Z]*C", arg))
            )
            for arg in args
        )
    if tool not in _LAUNCHERS:
        return True
    if any(arg.partition("=")[0] in _UNSAFE for arg in args):
        return False
    if tool in _ALIASES:
        # Other subcommands can run scripts or fetch additional packages.
        return bool(args) and args[0] in _ALIASES[tool] and _npm_pin(args[1:])
    if tool in {"npx", "bunx"}:
        return _npm_pin(args)
    if tool == "uvx":
        return _python_pin(args, pipx=False)
    if tool == "uv" and args[:2] == ["tool", "run"]:
        return _python_pin(args[2:], pipx=False)
    if tool == "pipx" and args[:1] == ["run"]:
        return _python_pin(args[1:], pipx=True)
    if tool in {"docker", "podman"}:
        if "compose" in args:
            return False
        if args[:1] == ["container"]:
            args = args[1:]
        if args[:1] == ["run"]:
            return _image_pin(args[1:])
    # Unknown options before a subcommand can change what it resolves to.
    return "run" not in args


def launchers(commands: list[list[str]]) -> list[dict[str, Any]]:
    """Collect unique launcher classifications in deterministic order.

    Args:
        commands: Exact argument vectors.

    Returns:
        Tool and pin pairs. One tool can have both pinned and floating uses.
    """
    pairs = set()
    for command, *args in commands:
        pairs.add((_tool(command), _pinned(command=command, args=args)))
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


def secret_references(value: Any) -> list[str]:
    """Return the ``${env:NAME}`` references a JSON subtree makes.

    Args:
        value: JSON subtree.

    Returns:
        Sorted variable names.

    Raises:
        ValueError: For non-reference environment or header values.
    """
    names: set[str] = set()
    _secrets(value=value, names=names)
    return sorted(names)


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
    if (role == "lifecycle" and "event" in data) or (
        role == "integration" and "server" in data
    ):
        _secrets(value=data, names=names)
        if "command" in data:
            argv_value = data["command"]
            if (
                not isinstance(argv_value, list)
                or not argv_value
                or not all(isinstance(arg, str) for arg in argv_value)
                or not argv_value[0].strip()
            ):
                raise ValueError("command must be a nonempty list of strings")
            commands.add(tuple(argv_value))
        if "url" in data:
            if not isinstance(data["url"], str) or not data["url"].strip():
                raise ValueError("MCP endpoint must be a nonempty string")
            endpoints.add(data["url"])
        if "event" in data:
            events.add(data["event"])
    elif role == "lifecycle":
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
