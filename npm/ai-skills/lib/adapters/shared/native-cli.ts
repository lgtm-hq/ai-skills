import { spawn } from "node:child_process";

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

/**
 * Run a CLI plugin command.
 */
export function spawnExec(command: string, args: string[]): Promise<ExecResult> {
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, { stdio: ["ignore", "pipe", "pipe"] });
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
 * `--scope <scope>` for a host CLI that takes it, else nothing (the host
 * registers user-wide and its adapter refuses other scopes).
 */
export function cliScopeArgs(agent: string, hostScope: Scope): string[] {
  const route = nativeRoute(agent);
  return route?.kind === "cli" && route.scopeFlag ? ["--scope", hostScope] : [];
}

/**
 * Uninstall one plugin through a host CLI, at the host scope its install
 * record registered (legacy records: `user`).
 */
export async function uninstallCliPlugin(args: {
  agent: string;
  pluginId: string;
  hostScope: Scope;
  marketplace?: string;
  exec?: (command: string, cliArgs: string[]) => Promise<ExecResult>;
}): Promise<void> {
  const cli = cliForAgent(args.agent);
  const exec = args.exec ?? spawnExec;
  const marketplace = args.marketplace ?? FIRST_PARTY_MARKETPLACE;
  const removed = await exec(cli, [
    "plugin",
    "uninstall",
    `${args.pluginId}@${marketplace}`,
    ...cliScopeArgs(args.agent, args.hostScope),
  ]);
  if (removed.status !== 0 && !isAlreadyAbsent(removed)) {
    throw new Error(`${cli} plugin uninstall failed: ${detail(removed)}`);
  }
}

/**
 * Host step that unregisters a first-party plugin at its recorded host
 * scope; compensated by reinstalling it at that same scope.
 */
export function cliUninstallOp(agent: string, pluginId: string, hostScope: Scope): HostExecOp {
  const cli = cliForAgent(agent);
  const plugin = `${pluginId}@${FIRST_PARTY_MARKETPLACE}`;
  const scope = cliScopeArgs(agent, hostScope);
  return {
    argv: [cli, "plugin", "uninstall", plugin, ...scope],
    compensate: [cli, "plugin", "install", plugin, ...scope],
    kind: "host-exec",
    step: "plugin-uninstall",
    tolerateAlreadyAbsent: true,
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
