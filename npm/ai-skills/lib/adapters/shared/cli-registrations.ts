import { realpath } from "node:fs/promises";
import { resolve } from "node:path";

import { readInstallState, readProjectReceipts, receiptView } from "../../journal/receipts.ts";
import { agentProjector, PROJECTOR_NATIVE } from "../../lockfile.ts";
import type {
  AgentInstall,
  GatewayLock,
  LockEnvironment,
  PluginLockEntry,
} from "../../lockfile.ts";
import {
  nativeRoute,
  nativeScopeRejection,
  nativeScopeSupport,
  recordedHostScope,
  recordedMarketplace,
} from "../hosts.ts";
import type { Scope, StateScope } from "../types.ts";

/** Reads every committed project-scope receipt (injectable for tests). */
export type ProjectReceiptReader = typeof readProjectReceipts;

/**
 * Whether a scope other than the one being removed still records this
 * plugin as CLI-native at the same host registration (#584).
 *
 * A `project` host registration (Claude Code `--scope project`) lives in
 * that project's own settings, so no other scope shares it. A `user`
 * registration (same host, plugin and marketplace) is shared by the global
 * record and every project record whose host CLI installed user-wide
 * (legacy `cli:<agent>` records), and so is checked against the global
 * state, the current directory's project state and every other project
 * receipt on this machine. Any ownership it cannot establish (an unreadable
 * or malformed lock or receipt, a dangling link) counts as a holder: the
 * registration is kept and a warning names why.
 *
 * Injected `readLock` helpers that ignore the scope argument (and return the
 * current lock) are treated as having no sibling.
 */
export async function otherScopeHoldsCliRegistration(args: {
  agent: string;
  hostScope: Scope;
  /** Marketplace of the registration (legacy records: `ai-skills`). */
  marketplace?: string;
  lockEnvironment?: LockEnvironment;
  pluginId: string;
  projectReceipts?: ProjectReceiptReader;
  readLock?: typeof readInstallState;
  scope: StateScope;
  warn?: (message: string) => void;
}): Promise<boolean> {
  // Only a host that really registers per project has registrations no
  // other scope can share; anything else is treated as user-wide.
  if (registeredHostScope(args.agent, { hostScope: args.hostScope }) === "project") {
    return false;
  }
  const marketplace = args.marketplace ?? recordedMarketplace({});
  const readLock = args.readLock ?? readInstallState;
  const environment = args.lockEnvironment ?? {};
  const keep = (why: string) => {
    args.warn?.(
      `keeping the ${args.agent} registration of ${args.pluginId}: ${why}, which may still own it`,
    );
    return true;
  };
  const holds = (lock: GatewayLock) => {
    const entry = lock.plugins[args.pluginId];
    const install = entry?.agents?.[args.agent];
    return Boolean(
      install &&
      nativeRoute(args.agent)?.kind === "cli" &&
      agentProjector(entry, args.agent) === PROJECTOR_NATIVE &&
      registeredHostScope(args.agent, install) === "user" &&
      recordedMarketplace(install) === marketplace,
    );
  };
  for (const sibling of ["global", "project"] as const) {
    if (sibling === args.scope) {
      continue;
    }
    let lock: GatewayLock;
    try {
      lock = await readLock(sibling, environment);
    } catch (error) {
      return keep(`cannot read the ${sibling} state (${message(error)})`);
    }
    if (lock.scope === sibling && holds(lock)) {
      return true;
    }
  }
  let found: Awaited<ReturnType<ProjectReceiptReader>>;
  try {
    found = await (args.projectReceipts ?? readProjectReceipts)(environment);
  } catch (error) {
    return keep(`cannot list project receipts (${message(error)})`);
  }
  if (found.unreadable.length > 0) {
    return keep(`cannot read ${found.unreadable.join(", ")}`);
  }
  const current = args.scope === "project" ? await realProject(environment.cwd) : null;
  return found.receipts.some((receipt) => receipt.root !== current && holds(receiptView(receipt)));
}

/**
 * Why a locked native record cannot be delivered again at `scope`, with the
 * steps to move it, or null when it can (#584). Removal never consults it.
 *
 * - The host's native route cannot serve the scope (Cursor and Copilot
 *   project scope).
 * - A project record whose host CLI registered user-wide (an earlier
 *   gateway): reinstalling it would keep changing every project.
 * - A record installed from the shared `ai-skills` marketplace on a host
 *   whose envelope names are now derived from their directory (Copilot): the
 *   old registration may still track an unpinned remote source.
 */
export function nativeRecordRefusal(
  pluginId: string,
  agent: string,
  entry: PluginLockEntry,
  scope: Scope,
): string | null {
  const install = entry.agents[agent];
  if (!install || agentProjector(entry, agent) !== PROJECTOR_NATIVE) {
    return null;
  }
  const unsupported = nativeScopeRejection(agent, scope);
  if (unsupported) {
    return unsupported;
  }
  const route = nativeRoute(agent);
  if (route?.kind !== "cli" || !install.root.startsWith("cli:")) {
    return null;
  }
  const flag = scope === "project" ? "--project" : "--global";
  const steps =
    `Run \`sk remove ${pluginId} ${flag} -a ${agent}\`, then install it again with ` + `${flag}.`;
  if (scope === "project" && recordedHostScope(install) !== "project") {
    return (
      `${pluginId} on ${agent} is recorded for this project, but an earlier gateway ` +
      `registered it user-wide; reinstalling it here would keep changing every project. ${steps}`
    );
  }
  if (install.marketplace === undefined && route.userMarketplace === undefined) {
    return (
      `${pluginId} on ${agent} was installed from the shared "${recordedMarketplace(install)}" ` +
      `marketplace by an earlier gateway, which may track an unpinned remote source. ${steps}`
    );
  }
  return null;
}

/**
 * Refuse the first locked native record of `agents` that cannot be
 * delivered again at `scope` (read-only).
 *
 * @throws {Error} With the refusal and its migration steps.
 */
export function assertDeliverableRecords(
  plugins: Record<string, PluginLockEntry>,
  pluginIds: readonly string[],
  agents: readonly string[] | null,
  scope: Scope,
): void {
  for (const pluginId of pluginIds) {
    const entry = plugins[pluginId];
    if (!entry) {
      continue;
    }
    for (const agent of agents ?? Object.keys(entry.agents)) {
      const refusal = nativeRecordRefusal(pluginId, agent, entry, scope);
      if (refusal) {
        throw new Error(refusal);
      }
    }
  }
}

/**
 * Host scope a record's registration really has: `project` only on a host
 * whose native route registers per project; anything else (including an
 * impossible recorded `project`) is user-wide.
 */
export function registeredHostScope(agent: string, install: { hostScope?: Scope }): Scope {
  return recordedHostScope(install) === "project" &&
    nativeScopeSupport(agent, "project")?.supported === true
    ? "project"
    : "user";
}

/** The registration a CLI-native record names. */
export function recordedRegistration(install: AgentInstall): {
  hostScope: Scope;
  marketplace: string;
} {
  return { hostScope: recordedHostScope(install), marketplace: recordedMarketplace(install) };
}

async function realProject(cwd: string | undefined): Promise<string> {
  const path = resolve(cwd ?? process.cwd());
  return realpath(path).catch(() => path);
}

function message(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}
