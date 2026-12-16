import { spawn } from "node:child_process";
import { lstat, realpath } from "node:fs/promises";
import { dirname, extname, isAbsolute, join } from "node:path";
import { fileURLToPath } from "node:url";

import { HOST_DEFINITIONS, nativeRoute } from "../hosts.ts";
import type { HostExecOp, Scope } from "../types.ts";

/**
 * Host CLI binary for native plugin install/uninstall, read from host definitions.
 */
export const CLI_BY_AGENT: Readonly<Record<string, string>> = Object.fromEntries(
  HOST_DEFINITIONS.flatMap((host) =>
    host.native?.kind === "cli" ? [[host.id, host.native.binary]] : [],
  ),
);

/**
 * Marketplace source name first-party plugins install from.
 *
 * Keep in sync with `.claude-plugin/marketplace.json` `name`.
 */
export const FIRST_PARTY_MARKETPLACE = "ai-skills";

/** Options a host command runs with. */
export interface ExecOptions {
  /** Working directory: the recorded project root of a project-scoped registration. */
  cwd?: string;
  /**
   * `dev:ino` the working directory must have. With it, the command runs
   * through the `exec-in-root` trampoline, which checks the directory it
   * actually got (not a path) before starting the command there.
   */
  identity?: string;
}

/** The trampoline next to this module, in the same form (`.ts` source or built `.js`). */
const EXEC_IN_ROOT = join(
  dirname(fileURLToPath(import.meta.url)),
  `exec-in-root${extname(fileURLToPath(import.meta.url))}`,
);

/** Host CLI runner. */
export type ExecFn = (
  command: string,
  args: string[],
  options?: ExecOptions,
) => Promise<ExecResult>;

/**
 * Run a CLI plugin command, in `options.cwd` when given. With an identity,
 * the command is bound to that very directory through the trampoline: the
 * path is resolved once, by the kernel, for the trampoline's own working
 * directory, which is then checked and inherited by the command.
 */
export function spawnExec(
  command: string,
  args: string[],
  options: ExecOptions = {},
): Promise<ExecResult> {
  const bound = options.cwd !== undefined && options.identity !== undefined;
  const [file, argv] = bound
    ? [process.execPath, [EXEC_IN_ROOT, command, ...args]]
    : [command, args];
  return new Promise((resolve, reject) => {
    const child = spawn(file, argv, {
      stdio: ["ignore", "pipe", "pipe"],
      ...(options.cwd === undefined ? {} : { cwd: options.cwd }),
      ...(bound ? { env: { ...process.env, AI_SKILLS_EXEC_ROOT_IDENTITY: options.identity } } : {}),
    });
    let stdout = "";
    let stderr = "";
    child.stdout.on("data", (chunk) => {
      stdout += chunk;
    });
    child.stderr.on("data", (chunk) => {
      stderr += chunk;
    });
    child.on("error", reject);
    child.on("close", (status) => {
      resolve({ status: status ?? 1, stderr, stdout });
    });
  });
}

/**
 * Physical identity (`dev:ino`) of a directory, read without following a
 * final symlink, or null when it cannot be read.
 */
export async function directoryIdentity(path: string): Promise<string | null> {
  const info = await lstat(path).catch(() => null);
  return info && info.isDirectory() && !info.isSymbolicLink() ? `${info.dev}:${info.ino}` : null;
}

/**
 * Refuse a recorded project root that is missing, not a directory, a symlink,
 * no longer its own real path, or (when `identity` was recorded) no longer
 * the same directory: a project-scoped host command run there would act on
 * another project's settings. The recorded path itself is checked; it is
 * never resolved again, so a symlink swapped in after validation is refused
 * rather than followed.
 *
 * @returns The `dev:ino` identity read by the same `lstat` that validated it.
 * @throws {Error} Naming the command and the root.
 */
export async function assertExecRoot(
  argv: readonly string[],
  cwd: string,
  identity?: string,
): Promise<string> {
  const refuse = (why: string) =>
    new Error(`Refusing to run ${argv.slice(0, 3).join(" ")} in ${cwd}: ${why}`);
  if (!isAbsolute(cwd)) {
    throw refuse("the recorded project root is not absolute");
  }
  const info = await lstat(cwd).catch(() => null);
  if (!info) {
    throw refuse("the recorded project root is missing");
  }
  if (info.isSymbolicLink() || !info.isDirectory()) {
    throw refuse("the recorded project root is not a real directory");
  }
  if ((await realpath(cwd)) !== cwd) {
    throw refuse("the recorded project root is redirected");
  }
  const seen = `${info.dev}:${info.ino}`;
  if (identity !== undefined && seen !== identity) {
    throw refuse("the recorded project root was replaced since it was validated");
  }
  return seen;
}

/** Where a host command runs: a validated project root and its identity. */
export interface ExecRoot {
  cwd: string;
  identity?: string;
}

/** A project root validated once for a transaction, with its identity pinned. */
export interface PinnedRoot extends ExecRoot {
  identity: string;
}

/**
 * Run `argv` through `exec`, in the recorded project root when one is given
 * (checked first, against its recorded identity; never the process directory).
 */
export async function runHostCommand(
  exec: ExecFn,
  argv: readonly string[],
  root: ExecRoot | undefined,
): Promise<ExecResult> {
  const [command, ...args] = argv;
  if (root === undefined) {
    return exec(command!, args);
  }
  // A project command needs the identity pinned when its root was validated:
  // without it nothing ties the run to that directory (#584).
  if (typeof root.identity !== "string" || root.identity === "") {
    throw new Error(
      `Refusing to run ${argv.slice(0, 3).join(" ")} in ${root.cwd}: no pinned identity`,
    );
  }
  await assertExecRoot(argv, root.cwd, root.identity);
  return exec(command!, args, { cwd: root.cwd, identity: root.identity });
}

/**
 * Validate a project root once (it must be its own real, unlinked
 * directory) and pin its identity, so every later host command in the same
 * transaction can prove it still runs in that very directory.
 *
 * @throws {Error} When the root is missing, linked or redirected.
 */
export async function pinnedExecRoot(root: string): Promise<PinnedRoot> {
  // The identity comes from the very `lstat` that validated the root: a
  // second read could see a replacement directory (or nothing at all).
  return { cwd: root, identity: await assertExecRoot(["project", "root", "check"], root) };
}

/** Whether an argv names a project-scoped host registration. */
export function isProjectScoped(argv: readonly string[] | null): boolean {
  if (!argv) {
    return false;
  }
  const flag = argv.indexOf("--scope");
  return flag !== -1 && argv[flag + 1] === "project";
}

/**
 * `--scope <scope>` for a host CLI that takes it, else nothing (the host
 * registers user-wide and its adapter refuses other scopes).
 */
export function cliScopeArgs(agent: string, hostScope: Scope): string[] {
  const route = nativeRoute(agent);
  return route?.kind === "cli" && route.scopeFlag ? ["--scope", hostScope] : [];
}

/** Where a recorded CLI registration lives. */
export interface RegistrationTarget {
  hostScope: Scope;
  /** Marketplace the plugin was installed from (legacy records: `ai-skills`). */
  marketplace?: string;
  /** Recorded project root (project host scope). */
  cwd?: string;
  /** `dev:ino` of the root when it was validated. */
  cwdIdentity?: string;
}

/**
 * Uninstall one plugin through a host CLI, at the host scope, marketplace and
 * project root its install record registered (legacy records: `user`,
 * `ai-skills`).
 */
export async function uninstallCliPlugin(
  args: RegistrationTarget & { agent: string; pluginId: string; exec?: ExecFn },
): Promise<void> {
  const op = cliUninstallOp(args.agent, args.pluginId, args);
  const removed = await runHostCommand(args.exec ?? spawnExec, op.argv, execRootOf(op));
  if (removed.status !== 0 && !isAlreadyAbsent(removed)) {
    throw new Error(`${op.argv[0]} plugin uninstall failed: ${detail(removed)}`);
  }
}

/**
 * Host step that unregisters a first-party plugin where its record says it
 * was registered; compensated by reinstalling it there.
 */
export function cliUninstallOp(
  agent: string,
  pluginId: string,
  target: RegistrationTarget,
): HostExecOp {
  const cli = cliForAgent(agent);
  const plugin = `${pluginId}@${target.marketplace ?? FIRST_PARTY_MARKETPLACE}`;
  const scope = cliScopeArgs(agent, target.hostScope);
  if (target.hostScope === "project" && target.cwd === undefined) {
    throw new Error(`${agent} ${plugin}: a project-scoped registration needs its project root`);
  }
  return {
    argv: [cli, "plugin", "uninstall", plugin, ...scope],
    compensate: [cli, "plugin", "install", plugin, ...scope],
    ...(target.hostScope === "project"
      ? {
          cwd: target.cwd!,
          ...(target.cwdIdentity === undefined ? {} : { cwdIdentity: target.cwdIdentity }),
        }
      : {}),
    kind: "host-exec",
    step: "plugin-uninstall",
    tolerateAlreadyAbsent: true,
  };
}

/** The recorded root of a host op, if it has one. */
export function execRootOf(op: Pick<HostExecOp, "cwd" | "cwdIdentity">): ExecRoot | undefined {
  if (op.cwd === undefined) {
    return undefined;
  }
  return op.cwdIdentity === undefined ? { cwd: op.cwd } : { cwd: op.cwd, identity: op.cwdIdentity };
}

/** The host registration a plugin install or uninstall argv names. */
export interface ParsedRegistration {
  agent: string;
  pluginId: string;
  marketplace: string;
  hostScope: Scope;
}

/**
 * Parse `<cli> plugin install|uninstall <plugin>@<marketplace> [--scope s]`,
 * or null for any other command.
 */
export function parseCliRegistration(argv: readonly string[]): ParsedRegistration | null {
  const [cli, word, verb, target, ...rest] = argv;
  const agent = Object.entries(CLI_BY_AGENT).find(([, binary]) => binary === cli)?.[0];
  if (!agent || word !== "plugin" || (verb !== "install" && verb !== "uninstall") || !target) {
    return null;
  }
  const at = target.lastIndexOf("@");
  if (at <= 0) {
    return null;
  }
  const flag = rest.indexOf("--scope");
  const hostScope = flag === -1 ? "user" : rest[flag + 1];
  if (hostScope !== "user" && hostScope !== "project") {
    return null;
  }
  return {
    agent,
    hostScope,
    marketplace: target.slice(at + 1),
    pluginId: target.slice(0, at),
  };
}

function cliForAgent(agent: string): string {
  const cli = CLI_BY_AGENT[agent];
  if (!cli) {
    throw new Error(`No native CLI projector for agent ${agent}`);
  }
  return cli;
}

export function isAlreadyPresent(result: ExecResult): boolean {
  const text = `${result.stdout} ${result.stderr}`.toLowerCase();
  return /\balready (exists|installed|added|present)\b/.test(text);
}

export function isAlreadyAbsent(result: ExecResult): boolean {
  const text = `${result.stdout} ${result.stderr}`.toLowerCase();
  if (/\balready (uninstalled|removed|absent)\b/.test(text)) {
    return true;
  }
  if (/\bmarketplace\b/.test(text)) {
    return false;
  }
  return (
    /\bplugin\b/.test(text) &&
    (/\bnot (found|installed)\b/.test(text) || /\bdoes not exist\b/.test(text))
  );
}

export function detail(result: ExecResult): string {
  return (result.stderr || result.stdout || `exit ${result.status}`).trim();
}

export interface ExecResult {
  status: number;
  stderr: string;
  stdout: string;
}
