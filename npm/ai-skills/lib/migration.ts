import { lstat, readdir } from "node:fs/promises";
import { homedir } from "node:os";
import { isAbsolute, join } from "node:path";

import { nullIfAbsent } from "./adapters/fs.ts";
import type { StateScope } from "./adapters/types.ts";
import { JournalTxn } from "./journal/journal.ts";
import { assertMigrationState, migrateV2, planMigration } from "./journal/migrate-v2.ts";
import { readReceipt, stateRoot } from "./journal/receipts.ts";
import { recoverState } from "./journal/recover.ts";
import { rollbackGeneration } from "./journal/rollback.ts";
import { getLockfilePath } from "./lockfile.ts";
import { parseArguments, validateUnattendedCommandOptions } from "./options.ts";
import { removeSkills } from "./gateway-commands.ts";

/** Prefer the artifact engine's newer rollback generation when both exist. */
async function hasArtifactJournal(): Promise<boolean> {
  const xdg = process.env.XDG_CONFIG_HOME;
  const config = xdg && isAbsolute(xdg) ? xdg : join(homedir(), ".config");
  for (const suffix of ["pending", "rollback"]) {
    if (await lstat(join(config, "ai-skills", "selection." + suffix)).catch(nullIfAbsent))
      return true;
  }
  return false;
}

/** Gate before either CLI opens a catalog, probes hosts, or writes state. */
export async function handleMigration(argv: string[]): Promise<boolean> {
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
    if (command === "install" && dry) {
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
  // Managed artifact removals use the engine's profile. Route an explicitly
  // selected project or native-only legacy bundle to its original adapter.
  if (command === "remove" && (project || user) && flags.includes("--bundle")) {
    const scope = project ? "project" : "global";
    const receipt = await readReceipt(scope);
    if (receipt?.legacyLockHash) {
      const { options } = parseArguments(argv);
      if (
        options.skills.length &&
        options.skills.every((name) => {
          const entry = receipt.plugins[name];
          return (
            entry?.origin?.startsWith("legacy:") &&
            (project ||
              Object.values(entry.agents).every((install) => install.mode === "native-plugin"))
          );
        })
      ) {
        validateUnattendedCommandOptions(options);
        await removeSkills(options);
        return true;
      }
    }
  }
  if (command === "rollback" && !flags.some((arg) => arg.startsWith("--profile"))) {
    for (const scope of scopes) {
      if (scope === "global" && (await hasArtifactJournal())) continue;
      const receipt = await readReceipt(scope);
      if (receipt?.legacyLockHash) {
        parseArguments(argv);
        console.log((await rollbackGeneration({ scope, dryRun: dry })).text);
        return true;
      }
    }
  }
  return false;
}
