import { lstat, readdir } from "node:fs/promises";
import { homedir } from "node:os";
import { dirname, join } from "node:path";

import { nullIfAbsent } from "./adapters/fs.ts";
import type { StateScope } from "./adapters/types.ts";
import { JournalTxn } from "./journal/journal.ts";
import { assertMigrationState, migrateV2, planMigration } from "./journal/migrate-v2.ts";
import { readReceipt, scopeStateDir, stateRoot } from "./journal/receipts.ts";
import { recoverState } from "./journal/recover.ts";
import { rollbackGeneration } from "./journal/rollback.ts";
import { getLockfilePath } from "./lockfile.ts";
import { parseArguments, validateUnattendedCommandOptions } from "./options.ts";
import { defaultProfilePath, readGatewayDeliveries, withProfileLock } from "./profile.ts";
import { removeSkills } from "./gateway-commands.ts";

/** Recover pending engine work first, otherwise undo the newest saved generation. */
async function artifactRollbackFirst(generation?: number): Promise<boolean> {
  const config = dirname(defaultProfilePath(process.env, homedir()));
  const stat = (path: string) => lstat(path, { bigint: true }).catch(nullIfAbsent);
  if (await stat(join(config, "selection.pending"))) return true;
  const artifact = await stat(join(config, "selection.rollback"));
  if (!artifact) return false;
  if (!generation) return true;
  // Rollback rewrites the receipt. Compare the original journals so restoring
  // a generation cannot make it newer than an intervening artifact update.
  const { dir } = await scopeStateDir("global");
  const gateway = await stat(join(dir, "generations", String(generation), "intent.json"));
  return !gateway || artifact.mtimeNs >= gateway.mtimeNs;
}

type RunEngine = (args: string[]) => Promise<void>;

/** Remove legacy deliveries with their original adapters, including mixed bundles. */
async function removeMigrated(argv: string[], scope: StateScope, runEngine?: RunEngine) {
  const receipt = await readReceipt(scope);
  if (!receipt?.legacyLockHash) return false;
  const normalized = argv.flatMap((arg) => {
    const match = /^(--bundle|--skill|--scope|--agent|--profile)=(.*)$/.exec(arg);
    return match ? [match[1]!, match[2]!] : [arg];
  });
  const index = normalized.indexOf("--profile");
  const path = index < 0 ? undefined : normalized[index + 1];
  if (index >= 0) {
    if (scope === "project" || !path || path.startsWith("-")) return false;
    normalized.splice(index, 2);
  }
  const dry = normalized.includes("--dry-run");
  const { options } = parseArguments(normalized.filter((arg) => arg !== "--dry-run"));
  const profilePath =
    scope === "global" ? (path ?? defaultProfilePath(process.env, homedir())) : null;
  const profile = profilePath ? await readGatewayDeliveries(profilePath) : null;
  const selected = (host: string) => !options.agents.length || options.agents.includes(host);
  const managed: string[] = [];
  const candidates = new Map<string, string>();
  for (const selector of options.skills) {
    const name = selector.split("/").at(-1)!;
    const entry = receipt.plugins[name];
    const id = entry && `${entry.vendor}/${name}`;
    if (
      !id ||
      !entry?.origin?.startsWith("legacy:") ||
      (selector !== name && selector !== id) ||
      (path && !profile?.imported.has(id))
    ) {
      if (scope === "project") return false;
      managed.push(selector);
      continue;
    }
    if (profile?.managed.get(id)?.some(selected)) managed.push(id);
    candidates.set(name, id);
  }
  const legacyDeliveries = (imported?: ReadonlySet<string>) => {
    const active = new Map<string, string[]>();
    for (const [name, id] of candidates) {
      // Imported file records are historical, even after engine removal.
      const hosts = Object.entries(receipt.plugins[name]!.agents)
        .filter(([, install]) => !imported?.has(id) || install.mode === "native-plugin")
        .map(([host]) => host);
      if (hosts.some(selected)) active.set(name, hosts);
    }
    return active;
  };
  const legacy = legacyDeliveries(profile?.imported);
  if (!legacy.size) return false;
  validateUnattendedCommandOptions(options, { requireAgents: false });
  // Finish the managed generation first. On failure, native installs stay
  // intact. A retry after a host failure sees gatewayImports and skips old files.
  if (managed.length) {
    if (!runEngine) throw new Error("Managed removal requires the packaged runtime");
    await runEngine([
      "remove",
      "--global",
      ...(path ? ["--profile", path] : []),
      ...managed.flatMap((id) => ["--bundle", id]),
      ...options.agents.flatMap((host) => ["--agent", host]),
      ...(dry ? ["--dry-run"] : []),
      ...(options.yes ? ["-y"] : []),
    ]);
    if (process.exitCode) return true;
  }
  if (dry) {
    for (const [name, hosts] of legacy) {
      for (const host of hosts.filter(selected)) console.log(`would remove\t${name}\t${host}`);
    }
    return true;
  }
  const removeLegacy = async (active: ReadonlyMap<string, string[]>) => {
    if (!active.size) return;
    await removeSkills(
      { ...options, skills: [...active.keys()] },
      { migration: { txn: receipt.txn, active } },
    );
  };
  if (profilePath) {
    // The engine takes this lock itself. An update can import files without
    // changing the gateway txn, so recheck and remove under the same lock.
    await withProfileLock(profilePath, async () => {
      const current = await readGatewayDeliveries(profilePath);
      await removeLegacy(legacyDeliveries(current.imported));
    });
  } else {
    await removeLegacy(legacy);
  }
  return true;
}

/** Gate before either CLI opens a catalog, probes hosts, or writes state. */
export async function handleMigration(argv: string[], runEngine?: RunEngine): Promise<boolean> {
  const command = argv[0];
  if (!command || argv.some((arg) => ["-h", "--help", "-V", "--version"].includes(arg)))
    return false;
  const flags = argv.slice(1);
  const scopeFlag = flags.indexOf("--scope");
  const requested =
    scopeFlag >= 0
      ? flags[scopeFlag + 1]
      : flags.find((arg) => arg.startsWith("--scope="))?.slice(8);
  const project = flags.includes("--project") || requested === "project";
  const user = flags.includes("--global") || flags.includes("-g") || requested === "user";
  if (
    (project && user) ||
    (scopeFlag >= 0 && !requested) ||
    (requested !== undefined && !["user", "project"].includes(requested))
  ) {
    throw new Error("Choose one scope: user or project");
  }
  const scopes: StateScope[] = project ? ["project"] : user ? ["global"] : ["global", "project"];
  const dry = flags.includes("--dry-run");
  const journal = join(stateRoot(), "journal");
  const pending = (await readdir(journal).catch(nullIfAbsent)) ?? [];
  let recoveringMigration = false;
  if (pending.length) {
    await assertMigrationState({});
    for (const name of pending) {
      if (name.endsWith(".tmp")) continue;
      const { intent } = await JournalTxn.load(join(journal, name));
      if (intent.kind !== "migrate" && !intent.next.restoreLegacy) continue;
      if (command !== "update" || dry || flags.includes("--frozen")) {
        throw new Error(`run "sk update" to recover migration of ${intent.root}`);
      }
      await assertMigrationState({ cwd: intent.root }, intent.scope);
      recoveringMigration = true;
    }
  }
  if (pending.length && command === "update" && !dry && !flags.includes("--frozen")) {
    const reports = await recoverState();
    for (const line of reports) console.warn(line);
    if (recoveringMigration) return true;
  }
  for (const scope of scopes) {
    const path = getLockfilePath(scope);
    if (!(await lstat(path).catch(nullIfAbsent))) continue;
    const plan = await planMigration(scope);
    if (!plan) continue;
    if (dry && (command === "install" || (command === "update" && !flags.includes("--frozen")))) {
      console.log(plan.lines.join("\n"));
      return true;
    }
    if (command !== "update" || dry || flags.includes("--frozen")) {
      throw new Error(`run "sk update" to migrate ${path}`);
    }
    const lines = await migrateV2(scope);
    if (lines) console.log(lines.join("\n"));
    return true;
  }
  if (
    command === "remove" &&
    (project || user) &&
    flags.some((arg) => /^--(bundle|skill)(=|$)/.test(arg)) &&
    !flags.some((arg) => /^--vendor(=|$)/.test(arg))
  ) {
    return removeMigrated(argv, project ? "project" : "global", runEngine);
  }
  if (command === "rollback" && !flags.some((arg) => arg.startsWith("--profile"))) {
    for (const scope of scopes) {
      const receipt = await readReceipt(scope);
      if (
        scope === "global" &&
        (await artifactRollbackFirst(receipt?.legacyLockHash ? receipt.generation : undefined))
      )
        return false;
      if (receipt?.legacyLockHash) {
        parseArguments(argv);
        console.log((await rollbackGeneration({ scope, dryRun: dry })).text);
        return true;
      }
    }
  }
  return false;
}
