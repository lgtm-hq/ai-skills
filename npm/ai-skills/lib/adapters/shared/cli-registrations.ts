import { realpath } from "node:fs/promises";
import { resolve } from "node:path";

import bundleCatalog from "../../../data/bundles.json" with { type: "json" };
import { loadBakedPlugin, loadVendors, retiredPluginMessage } from "../../catalog.ts";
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
import type { CliRegistration, Scope, StateScope } from "../types.ts";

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
export async function nativeRecordRefusal(
  pluginId: string,
  agent: string,
  entry: PluginLockEntry,
  scope: Scope,
): Promise<string | null> {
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
  const steps = await migrationSteps(pluginId, entry, scope);
  if (scope === "project" && recordedHostScope(install) !== "project") {
    return (
      `${pluginId} on ${agent} is recorded for this project, but an earlier gateway ` +
      `registered it user-wide; reinstalling it here would keep changing every project. ${steps}`
    );
  }
  // Omitted or explicit, the shared name is the old, unverifiable source.
  if (
    route.userMarketplace === undefined &&
    recordedMarketplace(install) === recordedMarketplace({})
  ) {
    return (
      `${pluginId} on ${agent} was installed from the shared "${recordedMarketplace(install)}" ` +
      `marketplace by an earlier gateway, which may track an unpinned remote source. ${steps}`
    );
  }
  return null;
}

/**
 * Commands that move a plugin off a record the gateway can no longer
 * deliver. `remove` takes the whole bundle off every host it is installed on
 * at this scope (it has no per-host removal), so the steps name every
 * affected host and reinstall all of them. The reinstall is checked against
 * the catalog first: a legacy record keyed by a single skill (such as
 * `lint`) cannot be reinstalled by that ID, so the steps name the catalog
 * bundle that ships it, or say plainly that nothing restores it. A vendor
 * plugin is offered a reinstall only while its vendor still ships it in the
 * current baked catalog: a retired or vanished ID gets a warning instead.
 */
export async function migrationSteps(
  pluginId: string,
  entry: PluginLockEntry,
  scope: Scope,
): Promise<string> {
  const hosts = Object.keys(entry.agents).sort();
  const agents = hosts.map((host) => `-a ${host}`).join(" ");
  const others =
    hosts.length > 1 ? ` (this removes it from every host here: ${hosts.join(", ")})` : "";
  const remove = `\`sk remove --bundle ${pluginId} --scope ${scope} ${agents} -y\`${others}`;
  const install = (bundle: string) =>
    `\`sk install --bundle ${bundle} --scope ${scope} ${agents} -y\``;
  const irreversible = (why: string) =>
    `${why}, so nothing reinstalls it after a removal. Remove it only if it is no longer ` +
    `needed: ${remove}.`;
  if (entry.vendor !== "lgtm-hq") {
    // A vendor plugin reinstalls by its ID only while the vendor still ships it.
    const retired = retiredPluginMessage((await loadVendors()).vendors, pluginId, entry.vendor);
    if (retired) {
      return irreversible(retired);
    }
    const baked = await loadBakedPlugin(pluginId).catch(() => null);
    if (baked?.vendor !== entry.vendor) {
      return irreversible(
        `\`${pluginId}\` (vendor ${entry.vendor}) is not in the current baked catalog`,
      );
    }
    return `Run ${remove}, then restore it with ${install(pluginId)}.`;
  }
  if (Object.hasOwn(CATALOG_BUNDLES, pluginId)) {
    return `Run ${remove}, then restore it with ${install(pluginId)}.`;
  }
  const shipping = Object.entries(CATALOG_BUNDLES)
    .filter(([, bundle]) => bundle.skills.includes(pluginId))
    .map(([id]) => id)
    .sort();
  if (shipping.length === 0) {
    return irreversible(`\`${pluginId}\` is not in any catalog bundle`);
  }
  return (
    `\`${pluginId}\` is not a catalog bundle of its own, so it cannot be reinstalled by that ` +
    `ID. Run ${remove}, then restore it with ${shipping.map(install).join(" or ")}` +
    ` (the whole bundle, ${pluginId} included).`
  );
}

/** First-party catalog bundles and their skills. */
const CATALOG_BUNDLES: Readonly<Record<string, { skills: readonly string[] }>> =
  bundleCatalog.groups;

/**
 * Refuse the first locked native record of `agents` that cannot be
 * delivered again at `scope` (read-only).
 *
 * @throws {Error} With the refusal and its migration steps.
 */
export async function assertDeliverableRecords(
  plugins: Record<string, PluginLockEntry>,
  pluginIds: readonly string[],
  agents: readonly string[] | null,
  scope: Scope,
): Promise<void> {
  for (const pluginId of pluginIds) {
    const entry = plugins[pluginId];
    if (!entry) {
      continue;
    }
    for (const agent of agents ?? Object.keys(entry.agents)) {
      const refusal = await nativeRecordRefusal(pluginId, agent, entry, scope);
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

/**
 * The registration fields a CLI-native record stores for a plan's
 * registration: remove and rollback act on exactly what was registered, and
 * the digest pins the rendered content.
 */
export function cliRecordFields(
  registration: CliRegistration | undefined,
): Pick<AgentInstall, "digest" | "hostScope" | "marketplace"> {
  return registration
    ? {
        digest: registration.digest,
        hostScope: registration.hostScope,
        marketplace: registration.marketplace,
      }
    : {};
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
