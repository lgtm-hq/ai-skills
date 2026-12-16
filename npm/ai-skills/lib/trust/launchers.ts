// Mirror ai_skills_engine.trust.surface. Both use the same golden argv cases.
const npmPin = /^(?:@[\w.-]+\/)?[\w.-]+@\d+\.\d+\.\d+(?:-[\w.-]+)?(?:\+[\w.-]+)?$/;
const pythonPin = /^[\w.-]+(?:\[[\w.,-]+\])?(?:==|@)\d+(?:\.\d+)*(?:[a-z]+\d+)?$/;
// Python's str.isspace() also covers the four ASCII information separators.
function hasWhitespace(value: string): boolean {
  for (const char of value) {
    if (/\p{White_Space}/u.test(char) || (char >= "\u001c" && char <= "\u001f")) return true;
  }
  return false;
}

const imagePin = /^[^@-][^@]*@sha256:[0-9a-f]{64}$/;
const shells = new Set("sh bash zsh dash ksh fish ash csh tcsh mksh".split(" "));
const wrappers = new Set(
  (
    "env sudo nice nohup cmd powershell pwsh xargs timeout time exec busybox " +
    "doas setsid chroot runuser su eval command start docker-compose"
  ).split(" "),
);
const aliases = new Map([
  ["bun", ["x"]],
  ["npm", ["exec", "x"]],
  ["pnpm", ["dlx"]],
  ["yarn", ["dlx"]],
]);
const launchers = new Set([
  "npx",
  "bunx",
  "uvx",
  "uv",
  "pipx",
  "docker",
  "podman",
  ...aliases.keys(),
]);
const nested = new Set([...shells, ...wrappers, ...launchers]);
const unsafe = new Set(["--with", "--index-url", "--extra-index-url", "--registry", "--pip-args"]);

function basename(command: string): string {
  return command
    .split(/[\\/]/)
    .at(-1)!
    .toLowerCase()
    .replace(/\.(?:exe|cmd|bat)$/, "");
}

function option(arg: string): boolean {
  return arg.startsWith("-");
}

function pinnedNpm(args: string[]): boolean {
  let explicit = false;
  for (let i = 0; i < args.length; i++) {
    const arg = args[i]!;
    if (arg === "-p" || arg === "--package" || arg.startsWith("--package=")) {
      const pkg = arg.startsWith("--package=") ? arg.slice("--package=".length) : (args[++i] ?? "");
      if (option(pkg) || !npmPin.test(pkg)) return false;
      explicit = true;
    } else if (!["-y", "--yes", "--no-install", "--bun", "--"].includes(arg)) {
      return !option(arg) && (explicit || npmPin.test(arg)) && !args.slice(i + 1).some(option);
    }
  }
  // An explicit package without a command may open an interactive shell.
  return false;
}

function pinnedPython(args: string[], pipx: boolean): boolean {
  if (!pipx && args[0] === "--python") {
    if (args.length < 3 || option(args[1]!)) return false;
    args = args.slice(2);
  }
  const flag = pipx ? "--spec" : "--from";
  if (args[0] === flag) args = args.slice(1);
  const first = args[0] ?? "";
  const pkg = first.startsWith(flag + "=") ? first.slice(flag.length + 1) : first;
  return (
    !option(pkg) &&
    pythonPin.test(pkg) &&
    (!pipx || pkg.includes("==")) &&
    !args.slice(1).some(option)
  );
}

function pinnedImage(args: string[]): boolean {
  for (let i = 0; i < args.length; i++) {
    const arg = args[i]!;
    if (
      [
        "-e",
        "--env",
        "-v",
        "--volume",
        "--platform",
        "--name",
        "--network",
        "-p",
        "--publish",
      ].includes(arg)
    ) {
      if (option(args[++i] ?? "-")) return false;
    } else if (!["--rm", "-i", "-it", "-t", "--interactive", "--tty"].includes(arg)) {
      return !hasWhitespace(arg) && imagePin.test(arg) && !args.slice(i + 1).some(option);
    }
  }
  return false;
}

function pinned(command: string, args: string[]): boolean {
  const tool = basename(command);
  if (!tool || hasWhitespace(command) || wrappers.has(tool)) return false;
  const operands = tool === "npm" && args[0] === "exec" ? args.slice(1) : args;
  if (operands.some((arg) => nested.has(basename(arg)))) return false;
  if (shells.has(tool)) {
    return !args.some(
      (arg) =>
        arg.split("=", 1)[0] === "--command" ||
        /^-[a-zA-Z]*c/.test(arg) ||
        (tool === "fish" && (arg.startsWith("--init-command") || /^-[a-zA-Z]*C/.test(arg))),
    );
  }
  if (!launchers.has(tool)) return true;
  if (args.some((arg) => unsafe.has(arg.split("=", 1)[0]!))) return false;
  const subcommands = aliases.get(tool);
  if (subcommands) {
    // Other subcommands can run scripts or fetch additional packages.
    return args[0] !== undefined && subcommands.includes(args[0]) && pinnedNpm(args.slice(1));
  }
  if (tool === "npx" || tool === "bunx") return pinnedNpm(args);
  if (tool === "uvx") return pinnedPython(args, false);
  if (tool === "uv" && args[0] === "tool" && args[1] === "run")
    return pinnedPython(args.slice(2), false);
  if (tool === "pipx" && args[0] === "run") return pinnedPython(args.slice(1), true);
  if (tool === "docker" || tool === "podman") {
    if (args.includes("compose")) return false;
    if (args[0] === "container") args = args.slice(1);
    if (args[0] === "run") return pinnedImage(args.slice(1));
  }
  return !args.includes("run");
}

/** Canonical Python order is Unicode code point order, then false before true. */
export function classifyLaunchers(commands: string[][]): { tool: string; pinned: boolean }[] {
  const pairs = new Map<string, Set<boolean>>();
  for (const [command, ...args] of commands) {
    const tool = basename(command!);
    const pins = pairs.get(tool) ?? new Set<boolean>();
    pairs.set(tool, pins.add(pinned(command!, args)));
  }
  return [...pairs]
    .sort(([a], [b]) => Buffer.compare(Buffer.from(a), Buffer.from(b)))
    .flatMap(([tool, pins]) =>
      [false, true].filter((pin) => pins.has(pin)).map((pinned) => ({ tool, pinned })),
    );
}
