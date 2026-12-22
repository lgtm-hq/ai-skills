import { dirname, join } from "node:path";

import { sha256 } from "../adapters/fs.ts";
import { recordedHostScope, recordedMarketplace } from "../adapters/hosts.ts";
import { otherScopeHoldsCliRegistration } from "../adapters/shared/cli-registrations.ts";
import { cliUninstallOp } from "../adapters/shared/native-cli.ts";
import type { AgentInstall, GatewayLock, LockEnvironment } from "../lockfile.ts";
import { assertRealDirectories, currentHash } from "./journal.ts";
import { scopeStateDir, stateRoot } from "./receipts.ts";
import type { PlannedOp } from "./recover.ts";

/** Derive both the host key and the undo command from the adapter, never the lock. */
async function registration(
  owner: string,
  host: string,
  install: AgentInstall,
  env: LockEnvironment,
) {
  const base = stateRoot(env);
  const hostScope = recordedHostScope(install);
  const marketplace = recordedMarketplace(install);
  const cwd = hostScope === "project" ? (await scopeStateDir("project", env)).root : undefined;
  const uninstall = cliUninstallOp(host, owner, { hostScope, marketplace, cwd });
  // Identical project commands register in different working directories.
  const key = sha256(JSON.stringify(cwd ? [cwd, ...uninstall.argv] : uninstall.argv));
  const path = join(base, "host-installs", key + ".json");
  const content = new TextEncoder().encode(
    JSON.stringify({
      owner,
      host,
      scope: hostScope,
      cwd,
      argv: uninstall.compensate,
      compensate: uninstall.argv,
    }) + "\n",
  );
  const origin = { adapter: "legacy-cli", host, owner };
  return { base, key, path, content, hash: sha256(content), origin };
}

/** One immutable record referenced by every scope sharing this CLI registration. */
export async function hostRecord(
  owner: string,
  host: string,
  install: AgentInstall,
  env: LockEnvironment,
  ops: PlannedOp[],
): Promise<void> {
  const { base, key, path, content, hash, origin } = await registration(owner, host, install, env);
  install.hostScope = recordedHostScope(install);
  install.marketplace = recordedMarketplace(install);
  install.hostInstall = key;
  await assertRealDirectories(base, dirname(path), "host install");
  const previous = await currentHash(path);
  if (previous === hash) return;
  if (previous !== null) throw new Error(`Changed host install: ${path}`);
  ops.push({
    base,
    roots: [path],
    origin,
    op: {
      kind: "write-file",
      path,
      content,
      hash,
      expectHash: null,
      mode: 0o600,
    },
  });
}

/** Release the record in the same journal as the last owner's CLI uninstall. */
export async function releasedHostRecords(
  selected: string[],
  lock: GatewayLock,
  env: LockEnvironment,
  warn: (line: string) => void,
): Promise<PlannedOp[]> {
  const ops: PlannedOp[] = [];
  for (const owner of selected) {
    for (const [host, install] of Object.entries(lock.plugins[owner]!.agents)) {
      if (!install.hostInstall || install.root !== `cli:${host}`) continue;
      const { base, key, path, hash, origin } = await registration(owner, host, install, env);
      if (
        key !== install.hostInstall ||
        (await otherScopeHoldsCliRegistration({
          agent: host,
          hostScope: recordedHostScope(install),
          marketplace: recordedMarketplace(install),
          pluginId: owner,
          scope: lock.scope,
          lockEnvironment: env,
        }))
      )
        continue;
      await assertRealDirectories(base, dirname(path), "host removal");
      if ((await currentHash(path)) !== hash) {
        warn(`kept modified or missing registration ${path}`);
        continue;
      }
      ops.push({
        base,
        roots: [path],
        origin,
        op: { kind: "remove-owned", path, expectHash: hash },
      });
    }
  }
  return ops;
}
