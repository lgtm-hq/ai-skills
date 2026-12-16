import { realpath } from "node:fs/promises";
import { resolve } from "node:path";

import { readInstallState, readProjectReceipts, receiptView } from "../../journal/receipts.ts";
import { agentProjector, PROJECTOR_NATIVE } from "../../lockfile.ts";
import type { GatewayLock, LockEnvironment } from "../../lockfile.ts";
import { nativeRoute, recordedHostScope } from "../hosts.ts";
import type { Scope, StateScope } from "../types.ts";

/** Reads every committed project-scope receipt (injectable for tests). */
export type ProjectReceiptReader = typeof readProjectReceipts;

/**
 * Whether a scope other than the one being removed still records this
 * plugin as CLI-native at the same host registration (#584).
 *
 * A `project` host registration (Claude Code `--scope project`) lives in
 * that project's own settings, so no other scope shares it. A `user`
 * registration is shared by the global record, every project record whose
 * host CLI installed user-wide (legacy `cli:<agent>` records), and so is
 * checked against the global state, the current directory's project state
 * and every other project receipt on this machine. An unreadable receipt
 * counts as a holder: the uninstall is skipped rather than stranding it.
 *
 * Injected `readLock` helpers that ignore the scope argument (and return the
 * current lock) are treated as having no sibling.
 */
export async function otherScopeHoldsCliRegistration(args: {
  agent: string;
  hostScope: Scope;
  lockEnvironment?: LockEnvironment;
  pluginId: string;
  projectReceipts?: ProjectReceiptReader;
  readLock?: typeof readInstallState;
  scope: StateScope;
  warn?: (message: string) => void;
}): Promise<boolean> {
  if (args.hostScope === "project") {
    return false;
  }
  const readLock = args.readLock ?? readInstallState;
  const environment = args.lockEnvironment ?? {};
  const holds = (lock: GatewayLock) => {
    const entry = lock.plugins[args.pluginId];
    const install = entry?.agents?.[args.agent];
    return Boolean(
      install &&
      nativeRoute(args.agent)?.kind === "cli" &&
      agentProjector(entry, args.agent) === PROJECTOR_NATIVE &&
      recordedHostScope(install) === "user",
    );
  };
  for (const sibling of ["global", "project"] as const) {
    if (sibling === args.scope) {
      continue;
    }
    const lock = await readLock(sibling, environment);
    if (lock.scope === sibling && holds(lock)) {
      return true;
    }
  }
  const { receipts, unreadable } = await (args.projectReceipts ?? readProjectReceipts)(environment);
  if (unreadable.length > 0) {
    args.warn?.(
      `skipping ${args.agent} CLI uninstall of ${args.pluginId}: cannot read ` +
        `${unreadable.join(", ")}, which may still own the user-scoped plugin`,
    );
    return true;
  }
  const current = args.scope === "project" ? await realProject(environment.cwd) : null;
  return receipts.some((receipt) => receipt.root !== current && holds(receiptView(receipt)));
}

async function realProject(cwd: string | undefined): Promise<string> {
  const path = resolve(cwd ?? process.cwd());
  return realpath(path).catch(() => path);
}
