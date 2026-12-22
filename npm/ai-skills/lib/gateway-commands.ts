import { configMutation, configImage, retireConfig, destination } from "./adapters/config.ts";
import { lstat, readdir, readlink, rmdir, unlink } from "node:fs/promises";
import { homedir } from "node:os";
import { dirname, join, relative, resolve, sep } from "node:path";

import {
  isMovedFromRepo,
  loadBakedPlugin,
  loadBundles,
  loadVendorIndex,
  loadVendors,
  retiredPluginMessage,
  unknownBundleMessage,
} from "./catalog.ts";
import type { VendorRecord } from "./catalog.ts";
import {
  agentProjector,
  allAgentSkillRoots,
  hashFile,
  hashLockEntryPath,
  isCliOwnedNativeInstall,
  LOCKFILE_VERSION,
  otherPluginSkillNames,
  pluginAgentNames,
  pluginSkillNames,
  PROJECTOR_EXPLODE,
  PROJECTOR_NATIVE,
  isPluginInstalled,
  pruneMissingLockEntries,
  reconcileLock,
  skillNamesFromFiles,
  stampDelivery,
} from "./lockfile.ts";
import { resolveScope } from "./options.ts";
import { getPackageVersion } from "./package-version.ts";
import { nativeRoute, recordedMarketplace } from "./adapters/hosts.ts";
import {
  nativeRoleEntryRoles,
  recordedFileRoles,
  roleEntryDirs,
  roleSharedFiles,
} from "./adapters/roles.ts";
import { findCatalogSourceRoot, ownedPluginTreeFiles } from "./adapters/cursor/drop.ts";
import { assertPlansInsideRoots, PlanApplyError, planOps } from "./adapters/execute.ts";
import {
  assertDeliverableRecords,
  cliRecordFields,
  otherScopeHoldsCliRegistration,
  registeredHostScope,
} from "./adapters/shared/cli-registrations.ts";
import { cliUninstallOp, pinnedExecRoot } from "./adapters/shared/native-cli.ts";
import {
  defaultStoreRoot,
  destSkillIsSymlink,
  pruneEmptyAncestors,
  pruneEmptyDirTrees,
  removeExplodedFiles,
  resolveExplodeSourceSkills,
  resolveTrackedPath,
  unlinkDestSkillSymlink,
} from "./adapters/shared/skill-explode.ts";
import { resolveEnvelope, mergeSharedIndexes } from "./adapters/envelope.ts";
import { jsonBytes, nodeReadOnlyFs, sha256 } from "./adapters/fs.ts";
import type { AdapterPlan, CliRegistration, RepoContext } from "./adapters/types.ts";
import {
  adapterFingerprints,
  composeInstallPlans,
  irreversibleEffects,
  receiptDelivery,
} from "./install-plan.ts";
import { readInstallState, readMarketplaceAdds } from "./journal/receipts.ts";
import type { Receipt } from "./journal/receipts.ts";
import { releasedHostRecords } from "./journal/legacy-host.ts";
import { withStateSession } from "./journal/recover.ts";
import type { DynamicOps, JournalHooks, PlannedOp } from "./journal/recover.ts";
import {
  carryCreated,
  findMarkerBlock,
  MarkerBlockTamperedError,
  parseMarkerConfigKey,
  removeMarkerBlock,
} from "./modes/marker-block.ts";
import {
  checkCatalogPackage,
  detectPolicyMarkers,
  requireMode,
  requireTransport,
  requireUnsignedCatalogAllowed,
} from "./policy/evaluate.ts";
import { loadPolicy } from "./policy/load.ts";
import type { PolicyInputs } from "./policy/load.ts";
import { aliasKey, fileModeFor, modeFromProjector, scopeFromState } from "./modes/plan.ts";
import {
  finalizeRepoPlans,
  guardTrackedRemovals,
  isWithin,
  hiddenOutputCheck,
  pruneExcludeBlock,
  readRepoContext,
  readShared,
  encodeAs,
} from "./modes/repo.ts";
import { isCode } from "./journal/durable.ts";
import { assertRealDirectories, currentHash } from "./journal/journal.ts";
import type { GitRunner } from "./modes/repo.ts";
import { runSkills, unmanagedRequiredMessage } from "./skills-runner.ts";

/**
 * Thrown when a locked plugin cannot be refreshed by design: it was retired
 * upstream, its vendor left the registry, or its saved repo is neither the
 * registry's nor a declared previous source. Updating every plugin skips these
 * with a warning; any other failure still propagates.
 */
export class PluginNotRefreshableError extends Error {
  readonly pluginId: string | undefined;

  constructor(message: string, pluginId?: string) {
    super(message);
    this.name = "PluginNotRefreshableError";
    this.pluginId = pluginId;
  }
}

/**
 * Refresh lock-managed plugins using the current package tag or vendor registry pins.
 *
 * Entries absent from every tracked agent directory are pruned instead of
 * reinstalled. Every lane is re-planned through its adapter and applied in one
 * journaled transaction; skills that left the catalog are removed (hash
 * verified) in the same transaction, and the receipt commits it.
 */
export async function updateSkills(
  options: {
    agents: string[];
    global: boolean;
    project: boolean;
    skills: string[];
    yes: boolean;
    keepGenerations?: number | null;
  },
  dependencies: {
    /** Host CLI runner; `options.cwd` is a project registration's recorded root. */
    exec?: import("./adapters/shared/native-cli.ts").ExecFn;
    hash?: typeof import("./lockfile.ts").hashFile;
    isInstalled?: Parameters<typeof pruneMissingLockEntries>[1];
    policyInputs?: PolicyInputs;
    journal?: JournalHooks;
    lockEnvironment?: Parameters<typeof reconcileLock>[1];
    now?: () => Date;
    run?: typeof runSkills;
    sourceRoot?: string | null;
    sourceSkills?: Record<string, string>;
    storeRoot?: string;
    warn?: (message: string) => void;
    /** Reads the project's repository (`repo-materialize`); injectable for tests. */
    git?: GitRunner;
  } = {},
): Promise<{ pruned: string[]; updated: string[] }> {
  const scope = resolveScope(options);
  const now = dependencies.now ?? (() => new Date());
  const hash = dependencies.hash ?? hashFile;
  const warn = dependencies.warn ?? ((message) => console.warn(message));
  const environment = dependencies.lockEnvironment ?? {};
  const policy = await loadPolicy({
    ...dependencies.policyInputs,
    cwd: environment.cwd,
    home: environment.home,
  });
  requireUnsignedCatalogAllowed(policy);
  requireTransport(policy, "file");
  // Read-only pass (#584): a selected native record that cannot be delivered
  // again at this scope is refused before the state lock, recovery or any
  // write, whether or not it is stale. It is checked again under the lock.
  const deliverable = (plugins: Record<string, import("./lockfile.ts").PluginLockEntry>) =>
    assertDeliverableRecords(
      plugins,
      Object.keys(options.skills.length > 0 ? pickPlugins(plugins, options.skills) : plugins),
      null,
      scopeFromState(scope),
    );
  await deliverable((await readInstallState(scope, environment)).plugins);
  return withStateSession(
    {
      env: environment,
      hooks: dependencies.exec ? { exec: dependencies.exec } : {},
      report: warn,
      scope,
      ...(dependencies.journal?.lockWaitMs === undefined
        ? {}
        : { lockWaitMs: dependencies.journal.lockWaitMs }),
    },
    async (session) => {
      // A package whose skill files are gone but whose role entries or marker
      // blocks are still live stays installed: the empty skill directory of a
      // role-only install is no sign that it was removed.
      const roleState = (pluginId: string, entry: import("./lockfile.ts").PluginLockEntry) =>
        liveRoleHosts(pluginId, entry, session.receipt, scope, environment);
      const { lock: prunedLock, pruned } = await pruneMissingLockEntries(
        session.view,
        async (pluginId, entry, lockScope) =>
          (await roleState(pluginId, entry)).size > 0 ||
          (dependencies.isInstalled
            ? dependencies.isInstalled(pluginId, entry, lockScope)
            : isPluginInstalled(pluginId, entry, lockScope)),
      );
      await deliverable(session.view.plugins);
      // The project root this session validated, pinned for host commands.
      const updateRoot = scope === "project" ? await pinnedExecRoot(session.root) : undefined;
      const selected = await selectPlugins(prunedLock.plugins, options.skills, "update");
      const { vendors } = await loadVendors();
      const updated = [];
      // Plugins named on the command line fail loudly; when updating everything,
      // one plugin that cannot be refreshed is skipped with a warning so it
      // cannot block the rest.
      const requested = options.skills.length > 0;
      for (const [pluginId, entry] of Object.entries(selected)) {
        try {
          if (entry.vendor !== "lgtm-hq") {
            const retired = retiredPluginMessage(vendors, pluginId, entry.vendor);
            if (retired) {
              throw new PluginNotRefreshableError(
                `${retired}. Run \`remove ${pluginId}\` to uninstall it.`,
                pluginId,
              );
            }
          }
          if (await pluginNeedsRefresh(pluginId, entry, prunedLock.scope, vendors, dependencies)) {
            if (entry.vendor !== "lgtm-hq") {
              // Fails closed when the vendor left the registry or the repo differs
              // from the pin without a declared move.
              resolveVendorSource(entry, vendors, pluginId);
            }
            updated.push(pluginId);
          }
        } catch (error: unknown) {
          // Only "cannot be refreshed" is skippable; refresh failures (network,
          // filesystem, integrity) must still fail the command.
          if (requested || !(error instanceof PluginNotRefreshableError)) {
            throw error;
          }
          warn(`Skipping update of ${pluginId}: ${error.message}`);
        }
      }
      if (updated.length === 0 && pruned.length === 0) {
        return { pruned, updated };
      }
      const catalogSkills: Record<string, string[]> = {};
      for (const pluginId of updated) {
        const entry = selected[pluginId]!;
        // The refresh delivers this skill list and keeps the package's
        // installed role entries: origin and lineage always apply, and every
        // role the package will still deliver afterwards must be allowed now.
        const skills = await currentPluginSkills(pluginId, entry);
        catalogSkills[pluginId] = skills;
        checkCatalogPackage(policy, sourceRepo(entry, vendors), [
          ...(skills.length > 0 ? ["skill"] : []),
          ...retainedRoles(pluginId, entry, session.receipt, scope, environment),
        ]);
        for (const agent of Object.keys(entry.agents)) {
          const locked = agentProjector(entry, agent);
          const deliveryScope = scopeFromState(scope);
          requireMode(
            policy,
            agent,
            deliveryScope,
            locked,
            detectPolicyMarkers(agent, dependencies.policyInputs?.env),
            modeFromProjector(locked, deliveryScope),
          );
        }
      }
      const owned: Record<
        string,
        Record<string, { root: string; files: Record<string, string> }>
      > = {};
      const registrations: Record<string, Record<string, CliRegistration>> = {};
      const plans: AdapterPlan[] = [];
      const repo =
        prunedLock.scope === "project"
          ? await readRepoContext(environment.cwd ?? process.cwd(), dependencies.git)
          : null;
      for (const pluginId of updated) {
        const entry = selected[pluginId]!;
        const skills = catalogSkills[pluginId]!;
        const composition = await updateComposition(pluginId, entry, skills, {
          dependencies,
          lock: prunedLock,
          scope: prunedLock.scope,
        });
        const pluginPlans = await composeInstallPlans(
          {
            ...composition,
            projection: repo?.projection ?? [],
            publisher: entry.vendor,
            receipt: session.receipt,
            repo,
            ...(updateRoot ? { projectRoot: updateRoot } : {}),
            marketplaceAdds: await readMarketplaceAdds(scope, environment, warn),
          },
          undefined,
          { finalize: false },
        );
        plans.push(...pluginPlans);
        owned[pluginId] = Object.fromEntries(
          pluginPlans.flatMap((plan) =>
            plan.owns && plan.role === "skill" ? [[plan.host, plan.owns]] : [],
          ),
        );
        // The refreshed registration (with its new content pin), by host.
        registrations[pluginId] = Object.fromEntries(
          pluginPlans.flatMap((plan) =>
            plan.registration && plan.role === "skill" ? [[plan.host, plan.registration]] : [],
          ),
        );
      }
      // One exclude edit (and one per shared file) for every updated plugin.
      // Plugins sharing a native envelope get one merged marketplace index.
      mergeSharedIndexes(plans);
      await finalizeRepoPlans(plans, nodeReadOnlyFs);
      await assertPlansInsideRoots(plans);
      for (const note of plans.flatMap((plan) => plan.notes)) {
        warn(note);
      }
      for (const effect of irreversibleEffects(plans)) {
        warn(`note: ${effect} is not undone by rollback`);
      }
      const installedAt = now().toISOString();
      const plugins: Record<string, import("./lockfile.ts").PluginLockEntry> = {};
      for (const [pluginId, entry] of Object.entries(prunedLock.plugins)) {
        if (!updated.includes(pluginId)) {
          plugins[pluginId] = entry;
          continue;
        }
        const hashed = await rematerializePluginFiles(
          entry,
          catalogSkills[pluginId] ?? pluginSkillNames(entry),
          hash,
          owned[pluginId] ?? {},
          await roleState(pluginId, entry),
          registrations[pluginId] ?? {},
        );
        if (Object.keys(hashed.agents).length === 0) {
          continue;
        }
        plugins[pluginId] = {
          ...hashed,
          installedAt,
          skills: catalogSkills[pluginId] ?? pluginSkillNames(entry),
          // A declared source move rewrites the saved repo to the vendor's current one.
          repo: sourceRepo(entry, vendors),
          sha: sourceSha(entry.vendor, entry.sha, vendors),
          version:
            entry.vendor === "lgtm-hq"
              ? getPackageVersion()
              : ((await loadBakedPlugin(pluginId))?.version ??
                sourceSha(entry.vendor, entry.sha, vendors)),
        };
      }
      // Renamed skills live under their receipt alias, not their name.
      const destinationOf = (pluginId: string, agent: string, skill: string) =>
        session.receipt?.aliases[aliasKey(pluginId, agent, "skill", skill)] ?? skill;
      const stale = updated.filter((pluginId) =>
        pluginSkillNames(selected[pluginId]!).some(
          (name) => !(catalogSkills[pluginId] ?? []).includes(name),
        ),
      );
      // Each retired skill's destination per host (its alias when renamed).
      const retired = stale.flatMap((pluginId) => {
        const entry = selected[pluginId]!;
        return pluginSkillNames(entry)
          .filter((name) => !(catalogSkills[pluginId] ?? []).includes(name))
          .flatMap((name) =>
            Object.entries(entry.agents).flatMap(([agent, install]) =>
              install.root.startsWith("cli:")
                ? []
                : [
                    {
                      agent,
                      dest: join(install.root, destinationOf(pluginId, agent, name)),
                      destName: destinationOf(pluginId, agent, name),
                      name,
                      pluginId,
                    },
                  ],
            ),
          );
      });
      const base =
        prunedLock.scope === "project" ? resolve(environment.cwd ?? process.cwd()) : null;
      // A retired skill's project store goes with its last consumer, exactly
      // as on remove (receipt-owned, unmodified, nothing still linking to it).
      const storeRoot = dependencies.storeRoot ?? defaultStoreRoot(prunedLock.scope, environment);
      const retiredStores = new Set(retired.map(({ destName }) => join(storeRoot, destName)));
      const store =
        base !== null && retired.length > 0
          ? await planStoreRelease(
              [...new Set(retired.map(({ pluginId }) => pluginId))],
              session.receipt,
              plugins,
              storeRoot,
              base,
              warn,
              (path) => [...retiredStores].some((dir) => path.startsWith(`${dir}${sep}`)),
              // Links this update replaces or removes no longer count; the
              // links it is about to create do.
              new Set(
                plans.flatMap((plan) =>
                  plan.ops.flatMap((op) => (op.kind === "remove-owned" ? [resolve(op.path)] : [])),
                ),
              ),
              plans.flatMap((plan) =>
                plan.ops.flatMap((op) =>
                  op.kind === "symlink"
                    ? [{ owner: plan.pluginId, target: resolve(dirname(op.path), op.target) }]
                    : [],
                ),
              ),
            )
          : { deletions: [], root: null, transfer: {} };
      if (base !== null) {
        for (const { dest } of retired) {
          await assertRealDirectories(base, dirname(dest), "update");
        }
      }
      if (repo) {
        // Retired skills are removed under the same repository policy.
        await guardTrackedRemovals(
          [...retired.map(({ dest }) => dest), ...store.deletions.map(({ path }) => path)],
          repo,
          new Set(Object.keys(session.receipt?.paths ?? {})),
          nodeReadOnlyFs,
        );
      }
      const delivery = receiptDelivery(session.receipt, plans);
      // A retired capability's alias goes with it.
      for (const { agent, name, pluginId } of retired) {
        delete delivery.aliases[aliasKey(pluginId, agent, "skill", name)];
      }
      const verifyHidden = hiddenOutputCheck(repo, dependencies.git);
      try {
        await session.transact({
          hooks: dependencies.journal,
          keepGenerations: options.keepGenerations,
          kind: "update",
          next: {
            artifactDigest: session.receipt?.artifactDigest ?? null,
            fingerprints: {
              // Adapters this transaction did not plan keep their recorded fingerprints.
              adapters: {
                ...session.receipt?.fingerprints.adapters,
                ...adapterFingerprints(plans),
              },
              policy: updated.length
                ? policy.fingerprint
                : (session.receipt?.fingerprints.policy ?? null),
            },
            ...delivery,
            plugins: stampDelivery(plugins, prunedLock.scope),
            transfer: store.transfer,
          },
          ops: planOps(plans),
          // Excluded output an ignore rule re-includes fails the update, which
          // rolls back (and is compensated, not rolled forward, after a crash).
          ...(verifyHidden ? { verify: verifyHidden } : {}),
          ...(stale.length === 0
            ? {}
            : {
                dynamic: async (ops: DynamicOps) => {
                  for (const pluginId of stale) {
                    await removeStalePluginSkills(
                      pluginId,
                      selected[pluginId]!,
                      catalogSkills[pluginId] ?? [],
                      {
                        catalogSkills,
                        hash,
                        lock: prunedLock,
                        pluginId,
                        destinationOf: (agent, skill) => destinationOf(pluginId, agent, skill),
                        removeDir: (path) => ops.removeDir(String(path)),
                        removeFile: (path) => ops.removeFile(String(path)),
                        warn,
                      },
                    );
                  }
                  if (store.root) {
                    await releaseStore(store.deletions, store.root, ops, warn);
                  }
                  if (repo) {
                    // Patterns nothing needs any more go with the retired output.
                    const pruned = await pruneExcludeBlock(repo, nodeReadOnlyFs);
                    if (pruned) {
                      await ops.writeShared(pruned.path, pruned.content, pruned.expectHash);
                    }
                  }
                },
                dynamicOrigin: {
                  origin: { adapter: "gateway", host: "", owner: "" },
                  roots: [
                    ...stale.flatMap((pluginId) => installRoots(selected[pluginId]!)),
                    ...(store.root ? [store.root] : []),
                  ],
                  ...(base !== null ? { base } : {}),
                },
              }),
        });
      } catch (error) {
        if (error instanceof PlanApplyError) {
          throw new Error(`Update rolled back: ${error.message}`);
        }
        throw error;
      }
      return { pruned, updated };
    },
  );
}

/**
 * Remove selected lock-managed plugins in one journaled transaction.
 *
 * Owned files are removed only when their hash still matches (modified ones
 * are kept and reported), CLI-native hosts are uninstalled inside the same
 * transaction, and the receipt drops the plugins at commit. A failure undoes
 * every removal from the journal's preimages.
 */
export async function removeSkills(
  options: {
    agents: string[];
    global: boolean;
    project: boolean;
    skills: string[];
    yes: boolean;
    keepGenerations?: number | null;
  },
  dependencies: {
    /** The receipt used for routing and hosts still managed by the gateway. */
    migration?: { txn: string; active: ReadonlyMap<string, string[]> };
    /** Host CLI runner; `options.cwd` is a project registration's recorded root. */
    exec?: import("./adapters/shared/native-cli.ts").ExecFn;
    hash?: typeof hashFile;
    journal?: JournalHooks;
    lockEnvironment?: Parameters<typeof reconcileLock>[1];
    run?: typeof runSkills;
    warn?: (message: string) => void;
    /** Reads the project's repository (exclude block); injectable for tests. */
    git?: GitRunner;
  } = {},
): Promise<string[]> {
  const scope = resolveScope(options);
  const hash = dependencies.hash ?? hashFile;
  const warn = dependencies.warn ?? ((message) => console.warn(message));
  const environment = dependencies.lockEnvironment ?? {};
  const repo =
    scope === "project"
      ? await readRepoContext(environment.cwd ?? process.cwd(), dependencies.git)
      : null;
  return withStateSession(
    {
      env: environment,
      hooks: dependencies.exec ? { exec: dependencies.exec } : {},
      report: warn,
      scope,
      ...(dependencies.journal?.lockWaitMs === undefined
        ? {}
        : { lockWaitMs: dependencies.journal.lockWaitMs }),
    },
    async (session) => {
      const lock = { ...session.view, plugins: { ...session.view.plugins } };
      // The project root this session validated, pinned for host commands.
      const projectRoot = scope === "project" ? await pinnedExecRoot(session.root) : undefined;
      const selected = Object.keys(await selectPlugins(lock.plugins, options.skills, "remove"));
      if (selected.length === 0) {
        return [];
      }
      const plugins = { ...lock.plugins };
      const migration = dependencies.migration;
      if (migration && session.receipt?.txn !== migration.txn)
        throw new Error("Gateway ownership changed during removal, retry");
      for (const id of selected) {
        delete plugins[id];
        if (!migration) continue;
        const entry = lock.plugins[id]!;
        const active = migration.active.get(id)!;
        const chosen = (host: string) => !options.agents.length || options.agents.includes(host);
        const subset = (hosts: string[]) => ({
          ...entry,
          agents: Object.fromEntries(hosts.map((host) => [host, entry.agents[host]!])),
        });
        const remaining = active.filter((host) => !chosen(host));
        if (remaining.length) plugins[id] = subset(remaining);
        lock.plugins[id] = subset(active.filter(chosen));
      }
      const home = resolve(environment.home ?? homedir());
      const base = scope === "project" ? resolve(environment.cwd ?? process.cwd()) : null;
      const roleBase = base ?? home;
      // The store belongs to the last consumer in this scope. Transfer
      // remaining links before removing any receipt-owned files.
      const store = await planStoreRelease(
        selected,
        session.receipt,
        plugins,
        defaultStoreRoot(scope, environment),
        roleBase,
        warn,
      );
      const envelopes = new Map<string, string>();
      let nativeBase = home;
      // Unregister first, so rollback restores the complete local plugin
      // (including config and payloads) before asking the CLI to install it.
      const uninstall: PlannedOp[] = [];
      for (const id of selected) {
        const entry = lock.plugins[id]!;
        for (const agent of partitionLockedLanes(entry).cliNative) {
          const install = entry.agents[agent]!;
          const hostScope = registeredHostScope(agent, install);
          const marketplace = recordedMarketplace(install);
          if (
            await otherScopeHoldsCliRegistration({
              agent,
              hostScope,
              lockEnvironment: environment,
              marketplace,
              pluginId: id,
              scope,
              warn,
            })
          )
            continue;
          const root = hostScope === "project" ? projectRoot : undefined;
          uninstall.push({
            op: cliUninstallOp(agent, id, {
              ...(root ? { cwd: root.cwd, cwdIdentity: root.identity } : {}),
              hostScope,
              marketplace,
            }),
            roots: [],
            origin: { adapter: "gateway", host: agent, owner: id },
          });
          if (
            hostScope === scopeFromState(scope) &&
            destination({
              host: agent,
              mode: "native-plugin",
              scope: hostScope,
              role: "integration",
            })
          ) {
            const target = await resolveEnvelope(
              nodeReadOnlyFs,
              agent,
              hostScope,
              { home },
              projectRoot?.cwd,
            );
            nativeBase = target.base;
            envelopes.set(id, join(target.root, id));
          }
        }
      }
      // Older installs recorded the link spelling. Translate only paths
      // beneath this scope's envelope, before matching receipt ownership.
      const nativeReceipt = resolvedNativeReceipt(session.receipt, home, nativeBase, envelopes);
      const roleEntries = ownedRoleEntries(selected, lock.plugins, nativeReceipt, {
        base: roleBase,
        nativeBase,
        envelopes,
        scope: scopeFromState(scope),
      });
      const claims = Object.values(nativeReceipt?.configKeys ?? {}).flatMap((entry) =>
        entry.claim ? [entry.claim] : [],
      );
      // Validate destinations independently of whole-file ownership. CLI plugins
      // live under the home even when registered for a project.
      const files = new Map<string, string>();
      for (const claim of claims) {
        if (!selected.includes(claim.package)) continue;
        const install = lock.plugins[claim.package]!.agents[claim.host];
        if (!install) continue;
        const context = {
          host: claim.host,
          role: claim.path[0] === "hooks" ? ("lifecycle" as const) : ("integration" as const),
          scope: scopeFromState(scope),
        };
        if (install.projector === "native") {
          const target = destination({ ...context, mode: "native-plugin" });
          const cli = install.root.startsWith("cli:");
          const root = cli ? envelopes.get(claim.package) : install.root;
          if (root && target && join(root, target) === claim.file)
            files.set(claim.file, cli ? nativeBase : home);
        } else {
          const target = destination({
            ...context,
            mode: context.scope === "user" ? "user-explode" : "repo-materialize",
          });
          if (target && join(roleBase, target) === claim.file) files.set(claim.file, roleBase);
        }
      }
      const configEdits = await Promise.all(
        [...files].map(async ([file, base]) => {
          const { original, expectHash, mode } = await configImage(nodeReadOnlyFs, base, file);
          const result = retireConfig(
            file,
            original,
            claims.filter((c) => c.file === file),
            selected,
            mode,
          );
          for (const message of result.notes) warn(message);
          const op = configMutation(file, expectHash, result);
          return (
            op && {
              op,
              roots: [file],
              base,
              origin: { adapter: "gateway", host: "", owner: "" },
            }
          );
        }),
      );
      // At user scope too, every directory from the home down to a role entry
      // or a marker block's shared file must be real: a symlinked rules
      // directory, plugin tree or `~/.codex` would send the change outside
      // the scope. The same base confines each op and its rollback inverse.
      for (const entry of roleEntries) {
        await assertRealDirectories(entry.base, dirname(entry.path), "remove");
      }
      for (const path of markerFiles(selected, session.receipt)) {
        await assertRealDirectories(roleBase, dirname(path), "remove");
      }
      const removalBase = migration ? roleBase : base;
      if (removalBase !== null) {
        for (const path of selected.flatMap((id) => installedDestinations(lock.plugins[id]!))) {
          await assertRealDirectories(removalBase, dirname(path), "remove");
        }
      }
      if (repo) {
        // Enforce the current repository policy on everything this removal
        // would delete or rewrite, before the first write.
        await guardTrackedRemovals(
          [
            ...selected.flatMap((pluginId) => installedDestinations(lock.plugins[pluginId]!)),
            ...roleEntries.filter((entry) => entry.base === roleBase).map(({ path }) => path),
            ...store.deletions.map(({ path }) => path),
            // A marker block is owned by key (receipt `configKeys`), never as a
            // file, and its removal is hash-checked against the receipt. Under
            // committed output that is the ownership check, so a tracked shared
            // file may lose its block; excluded output still never edits a
            // tracked file.
            ...(repo.output === "excluded"
              ? [...files.keys(), ...markerFiles(selected, session.receipt)]
              : []),
          ],
          repo,
          new Set(Object.keys(session.receipt?.paths ?? {})),
          nodeReadOnlyFs,
        );
      }
      try {
        await session.transact({
          dynamic: async (ops) => {
            // Before the plugin trees: a native tree's folder is removed only
            // once its role entries are gone.
            await removeRoleEntries(roleEntries, ops, warn);
            for (const pluginId of selected) {
              await removePlugin(pluginId, lock.plugins[pluginId]!, ops, {
                hash,
                warn,
              });
            }
            if (store.root) {
              await releaseStore(store.deletions, store.root, ops, warn, roleBase);
            }
            await removeSharedEdits(selected, session.receipt, repo, ops, warn, roleBase);
          },
          dynamicOrigin: {
            origin: { adapter: "gateway", host: "", owner: "" },
            roots: [
              ...selected.flatMap((pluginId) => installRoots(lock.plugins[pluginId]!)),
              ...new Set(roleEntries.map(({ path, pruneTo }) => pruneTo ?? dirname(path))),
              ...(store.root ? [store.root] : []),
              // Shared files the gateway generated may go once empty.
              ...files.keys(),
              ...createdMarkerFiles(selected, session.receipt),
            ],
            ...(removalBase !== null ? { base: removalBase } : {}),
          },
          hooks: dependencies.journal,
          keepGenerations: options.keepGenerations,
          kind: "remove",
          next: {
            artifactDigest: session.receipt?.artifactDigest ?? null,
            // Plugins that stay keep the adapters that delivered them.
            fingerprints: {
              adapters: { ...session.receipt?.fingerprints.adapters },
              policy: session.receipt?.fingerprints.policy ?? null,
            },
            plugins,
            transfer: store.transfer,
            // A generated shared file stays generated for the blocks left in it.
            configKeys: carryCreated(
              session.receipt?.configKeys ?? {},
              Object.fromEntries(
                Object.entries(session.receipt?.configKeys ?? {}).filter(
                  ([, owned]) => !selected.includes(owned.owner),
                ),
              ),
            ),
          },
          ops: [
            ...uninstall,
            ...(await releasedHostRecords(selected, lock, environment, warn)),
            ...(await retireMarketplace(envelopes, nativeReceipt, nativeBase, warn)),
            ...configEdits.filter((entry) => entry !== null),
          ],
        });
      } catch (error) {
        if (error instanceof PlanApplyError) {
          throw new Error(`Remove rolled back: ${error.message}`);
        }
        throw error;
      }
      return selected;
    },
  );
}

/**
 * What removing `removed` does to the scope's shared skill store.
 *
 * Candidates come only from the receipt: files a removed plugin owns strictly
 * inside the store root. A file a remaining plugin still links to passes to
 * that plugin with its recorded hash (`transfer`), so the last consumer's
 * removal releases it. Every other candidate is deleted only while it still
 * matches its recorded hash and no directory between the project and the
 * file (the store root included) is a symlink; anything else is kept.
 */
async function planStoreRelease(
  removed: string[],
  receipt: Receipt | null,
  remaining: Record<string, import("./lockfile.ts").PluginLockEntry>,
  storeRoot: string,
  base: string,
  warn: (message: string) => void,
  include: (path: string) => boolean = () => true,
  replaced: ReadonlySet<string> = new Set(),
  planned: Array<{ owner: string; target: string }> = [],
): Promise<{
  deletions: Array<{ path: string; hash: string }>;
  root: string | null;
  transfer: Record<string, string>;
}> {
  const owners = new Set(removed);
  const candidates = Object.entries(receipt?.paths ?? {}).filter(([path, owned]) => {
    const offset = relative(storeRoot, path);
    return owners.has(owned.owner) && offset !== "" && isWithin(offset) && include(path);
  });
  if (candidates.length === 0) {
    return { deletions: [], root: null, transfer: {} };
  }
  const consumers = [
    ...(await linkedTargets(remaining)).filter(({ dest }) => !replaced.has(resolve(dest))),
    ...planned,
  ];
  const transfer: Record<string, string> = {};
  const deletions: Array<{ path: string; hash: string }> = [];
  for (const [path, owned] of candidates) {
    const consumer = consumers.find(({ target }) => isWithin(relative(target, path)));
    if (consumer) {
      transfer[path] = consumer.owner;
      continue;
    }
    if (!(await plainPathBelow(base, path))) {
      warn(`kept ${path}: a directory on its path is a symlink`);
      continue;
    }
    if ((await currentHash(path)) === owned.hash) {
      deletions.push({ hash: owned.hash, path });
    }
  }
  return { deletions, root: storeRoot, transfer };
}

/**
 * Whether `path` lies below the trusted `root` through real directories
 * only: no directory between the root and `path` is a symlink.
 */
async function plainPathBelow(root: string, path: string): Promise<boolean> {
  const offset = relative(root, dirname(path));
  if (!isWithin(offset)) {
    return false;
  }
  let current = root;
  // The trusted base itself is not checked; everything below it is.
  for (const part of offset.split(sep).filter(Boolean)) {
    current = join(current, part);
    try {
      if ((await lstat(current)).isSymbolicLink()) {
        return false;
      }
    } catch (error) {
      if (isAbsentFsError(error)) {
        return false;
      }
      throw error;
    }
  }
  return true;
}

/**
 * Delete released store files, then the directories that held them once
 * empty (deepest first, never the store root itself).
 */
async function releaseStore(
  deletions: Array<{ path: string; hash: string }>,
  root: string,
  ops: DynamicOps,
  warn: (message: string) => void,
  base?: string,
): Promise<void> {
  const dirs = new Set<string>();
  for (const { hash, path } of deletions) {
    try {
      // Checked again inside the transaction: an edit made after planning is kept.
      await ops.removeFile(path, hash, base);
    } catch (error) {
      if (!isCode(error, "ECHANGED", "ENOENT")) {
        throw error;
      }
      warn(`kept ${path}: it changed since it was installed`);
      continue;
    }
    for (let dir = dirname(path); dir !== root && isWithin(relative(root, dir));) {
      dirs.add(dir);
      dir = dirname(dir);
    }
  }
  for (const dir of [...dirs].sort((left, right) => right.length - left.length)) {
    try {
      await ops.removeDir(dir, base);
    } catch (error) {
      if (!isAbsentOrOccupied(error)) {
        throw error;
      }
    }
  }
}

/**
 * Real directories the remaining plugins' symlinked destinations point at,
 * with the plugin that links there.
 */
async function linkedTargets(
  plugins: Record<string, import("./lockfile.ts").PluginLockEntry>,
): Promise<Array<{ dest: string; owner: string; target: string }>> {
  const targets: Array<{ dest: string; owner: string; target: string }> = [];
  for (const [owner, entry] of Object.entries(plugins)) {
    for (const install of Object.values(entry.agents)) {
      if (install.root.startsWith("cli:")) {
        continue;
      }
      for (const name of skillNamesFromFiles(install.files)) {
        const dest = join(install.root, name);
        try {
          if ((await lstat(dest)).isSymbolicLink()) {
            targets.push({ dest, owner, target: resolve(dirname(dest), await readlink(dest)) });
          }
        } catch (error) {
          if (!isAbsentFsError(error)) {
            throw error;
          }
        }
      }
    }
  }
  return targets;
}

/**
 * Destination directories (or files) a plugin record's agents installed.
 */
function installedDestinations(entry: import("./lockfile.ts").PluginLockEntry): string[] {
  return Object.values(entry.agents).flatMap((install) =>
    install.root.startsWith("cli:")
      ? []
      : [...new Set(Object.keys(install.files).map((file) => file.split("/")[0]!))].map((first) =>
          join(install.root, first),
        ),
  );
}

interface RoleRemoval {
  path: string;
  hash: string;
  base: string;
  pruneTo?: string;
}

function resolvedNativeReceipt(
  receipt: Receipt | null,
  home: string,
  base: string,
  envelopes: Map<string, string>,
): Receipt | null {
  const plugin = envelopes.values().next().value;
  const native = join(home, ".ai-skills/native");
  if (!receipt || !plugin || native === base) return receipt;
  const root = dirname(plugin);
  const logical = join(native, relative(base, root));
  const resolveFile = (file: string) =>
    file.startsWith(logical + sep) && resolve(file) === file
      ? join(root, relative(logical, file))
      : file;
  return {
    ...receipt,
    paths: Object.fromEntries(
      Object.entries(receipt.paths).map(([file, owned]) => [resolveFile(file), owned]),
    ),
    configKeys: Object.fromEntries(
      Object.entries(receipt.configKeys).map(([key, entry]) => [
        key,
        entry.claim
          ? { ...entry, claim: { ...entry.claim, file: resolveFile(entry.claim.file) } }
          : entry,
      ]),
    ),
  };
}

/**
 * Role entries (rules, agents, commands) the removed plugins own: receipt
 * paths in a role directory of this scope or of a removed native tree.
 */
function ownedRoleEntries(
  removed: string[],
  plugins: Record<string, import("./lockfile.ts").PluginLockEntry>,
  receipt: Receipt | null,
  context: {
    base: string;
    nativeBase: string;
    scope: "user" | "project";
    envelopes: Map<string, string>;
  },
): RoleRemoval[] {
  const roots = removed.flatMap((id) => installRoots(plugins[id]!));
  const dirs = new Set(roleEntryDirs(context.scope, context.base, roots));
  // Loose payloads and native tree payloads use different storage roots.
  const payloads = removed.flatMap((owner) =>
    Object.entries(plugins[owner]!.agents).flatMap(([host, install]) => {
      // CLI files are handled only for envelopes actually being unregistered.
      if (install.root.startsWith("cli:")) return [];
      const root =
        agentProjector(plugins[owner]!, host) === PROJECTOR_NATIVE
          ? join(install.root, "payloads")
          : join(context.base, ".ai-skills/executables");
      return [{ owner, root, prefix: join(root, host) + sep }];
    }),
  );
  return Object.entries(receipt?.paths ?? {})
    .flatMap(([path, { owner, hash }]): RoleRemoval[] => {
      if (!removed.includes(owner)) return [];
      const plugin = context.envelopes.get(owner);
      if (plugin && path.startsWith(plugin + sep))
        return [{ path, hash, base: context.nativeBase, pruneTo: plugin }];
      const payload = payloads.find((p) => p.owner === owner && path.startsWith(p.prefix));
      if (payload) return [{ path, hash, base: context.base, pruneTo: payload.root }];
      return dirs.has(dirname(path)) ||
        roots.some((root) => path === join(root, "mcp.json") || path === join(root, ".mcp.json"))
        ? [{ path, hash, base: context.base }]
        : [];
    })
    .sort((left, right) => (left.path < right.path ? -1 : 1));
}

/**
 * Delete role entries, hash-checked: an edited entry is kept and reported.
 * Their directories go too once empty.
 */
async function removeRoleEntries(
  entries: RoleRemoval[],
  ops: DynamicOps,
  warn: (message: string) => void,
): Promise<void> {
  const dirs = new Map<string, string>();
  for (const { hash, path, base, pruneTo } of entries) {
    dirs.set(dirname(path), base);
    if (pruneTo) {
      for (let dir = dirname(path); dir.startsWith(pruneTo + sep); dir = dirname(dir))
        dirs.set(dirname(dir), base);
    }
    try {
      await ops.removeFile(path, hash, base);
    } catch (error) {
      const code = error && typeof error === "object" && "code" in error ? error.code : null;
      if (code === "ENOENT") {
        continue;
      }
      if (code !== "ECHANGED") {
        throw error;
      }
      warn(`kept ${path}: it changed since it was installed`);
    }
  }
  for (const [dir, base] of [...dirs].sort(([a], [b]) => b.length - a.length)) {
    try {
      await ops.removeDir(dir, base);
    } catch (error) {
      if (!isAbsentOrOccupied(error)) {
        throw error;
      }
    }
  }
}

/**
 * Shared files the gateway created for marker blocks the removed plugins own.
 */
function createdMarkerFiles(removed: string[], receipt: Receipt | null): string[] {
  const owners = new Set(removed);
  return Object.entries(receipt?.configKeys ?? {}).flatMap(([configKey, owned]) => {
    const block = parseMarkerConfigKey(configKey);
    return block && owners.has(owned.owner) && owned.created ? [block.path] : [];
  });
}

/**
 * Shared files holding marker blocks the removed plugins own.
 */
function markerFiles(removed: string[], receipt: Receipt | null): string[] {
  const owners = new Set(removed);
  return Object.entries(receipt?.configKeys ?? {}).flatMap(([configKey, owned]) => {
    const block = parseMarkerConfigKey(configKey);
    return block && owners.has(owned.owner) ? [block.path] : [];
  });
}

/**
 * Undo the shared-file edits of removed plugins, journaled with preimages.
 *
 * Each removed plugin's marker blocks come out (hash-checked: an edited
 * block is kept and reported, never removed). A shared file the gateway
 * created that is left empty is deleted rather than left behind. The exclude
 * block then keeps only patterns that still name something on disk, and goes
 * away entirely once nothing it lists remains.
 */
async function removeSharedEdits(
  removed: string[],
  receipt: Receipt | null,
  repo: RepoContext | null,
  ops: DynamicOps,
  warn: (message: string) => void,
  base: string,
): Promise<void> {
  const owners = new Set(removed);
  // Files are read once per file, so several removed blocks in one file
  // combine into one edit.
  const created = new Set<string>();
  const texts = new Map<string, { text: string; hash: string; original: string }>();
  for (const [configKey, owned] of Object.entries(receipt?.configKeys ?? {})) {
    const block = parseMarkerConfigKey(configKey);
    if (!block || !owners.has(owned.owner)) {
      continue;
    }
    if (owned.created) {
      created.add(block.path);
    }
    let current = texts.get(block.path);
    if (current === undefined) {
      const read = await readShared(nodeReadOnlyFs, block.path, "utf8");
      if (read === null) {
        continue;
      }
      current = { hash: read.hash, original: read.text, text: read.text };
      texts.set(block.path, current);
    }
    try {
      // Checked against the receipt's hash as well as the block's own marker.
      current.text = removeMarkerBlock(current.text, block.key, block.path, owned.hash);
    } catch (error) {
      if (!(error instanceof MarkerBlockTamperedError)) {
        throw error;
      }
      warn(`kept ${block.path}: ${error.message}`);
    }
  }
  for (const [path, { hash, original, text }] of texts) {
    if (text === original) {
      continue;
    }
    if (text === "" && created.has(path)) {
      await ops.removeFile(path, hash, base);
      continue;
    }
    await ops.writeShared(path, encodeAs(text, "utf8"), hash, true, base);
  }
  if (repo) {
    const pruned = await pruneExcludeBlock(repo, nodeReadOnlyFs);
    if (pruned) {
      await ops.writeShared(pruned.path, pruned.content, pruned.expectHash);
    }
  }
}

/**
 * Journaled removal of the hash-verified plugin tree.
 */
async function removePlugin(
  pluginId: string,
  entry: import("./lockfile.ts").PluginLockEntry,
  ops: DynamicOps,
  context: {
    hash: typeof hashFile;
    warn: (message: string) => void;
  },
): Promise<void> {
  const removeFile = (path: unknown) => ops.removeFile(String(path));
  const removeDir = (path: unknown) => ops.removeDir(String(path));
  const explodeFiles = explodeTrackedFiles(entry);
  if (explodeFiles.length > 0) {
    await removeExplodedFiles({
      files: explodeFiles,
      hash: context.hash,
      pluginId,
      removeDir,
      removeFile,
      warn: context.warn,
    });
  }
  const classified = await classifyPluginFiles(pluginId, entry, {
    hash: context.hash,
    warn: context.warn,
  });
  const lanes = partitionLockedLanes(entry);
  await deleteVerifiedFiles(classified.verified, {
    modifiedSkills: classified.modifiedSkills,
    removeDir,
    removeFile,
  });
  for (const agent of lanes.treeNative) {
    const pluginDir = entry.agents[agent]?.root;
    if (!pluginDir) {
      continue;
    }
    try {
      await removeDir(pluginDir);
    } catch (error) {
      // Untracked files remain (or it is already gone): keep the folder.
      // Anything else is a real failure and rolls the remove back.
      if (!isAbsentOrOccupied(error)) {
        throw error;
      }
    }
  }
}

/** Retire only our entries from an unchanged generated Claude marketplace. */
async function retireMarketplace(
  envelopes: Map<string, string>,
  receipt: Receipt | null,
  nativeBase: string,
  warn: (line: string) => void,
): Promise<PlannedOp[]> {
  const plugin = envelopes.values().next().value;
  if (!plugin || !receipt) return [];
  const path = join(dirname(plugin), ".claude-plugin/marketplace.json");
  const owned = receipt.paths[path];
  if (!owned) return [];
  const { original, expectHash } = await configImage(nodeReadOnlyFs, nativeBase, path);
  if (!original || expectHash !== owned.hash) {
    warn(`kept modified or missing marketplace ${path}`);
    return [];
  }
  const index = JSON.parse(Buffer.from(original, "base64").toString("utf8"));
  const remaining = index.plugins.filter((entry: { name: string }) => !envelopes.has(entry.name));
  if (remaining.length === index.plugins.length) return [];
  const content = jsonBytes({ ...index, plugins: remaining });
  const owner =
    remaining.find((entry: { name: string }) => receipt.plugins[entry.name])?.name ?? owned.owner;
  return [
    {
      base: nativeBase,
      roots: [path],
      origin: { adapter: "gateway", host: "", owner },
      op: remaining.length
        ? { kind: "write-file", path, content, hash: sha256(content), expectHash }
        : { kind: "remove-owned", path, expectHash },
    },
  ];
}

/**
 * Whether an rmdir failure only means the directory is non-empty or absent.
 */
function isAbsentOrOccupied(error: unknown): boolean {
  return Boolean(
    error &&
    typeof error === "object" &&
    "code" in error &&
    ["ENOTEMPTY", "EEXIST", "ENOENT", "ENOTDIR"].includes(String(error.code)),
  );
}

/**
 * Filesystem roots a plugin record owns paths under (CLI records own none).
 */
function installRoots(entry: import("./lockfile.ts").PluginLockEntry): string[] {
  return Object.values(entry.agents).flatMap((install) =>
    typeof install.root === "string" && !install.root.startsWith("cli:") ? [install.root] : [],
  );
}

/**
 * List lock-managed plugins for the selected scope.
 */
export async function listSkills(
  options: { global: boolean; project: boolean },
  dependencies: {
    lockEnvironment?: Parameters<typeof reconcileLock>[1];
    readLock?: typeof readInstallState;
  } = {},
): Promise<
  Array<
    {
      agentNames: string[];
      agentStatus: Record<string, "" | "MISSING" | "MODIFIED">;
      name: string;
      skills: string[];
      status: "" | "MISSING" | "MODIFIED";
    } & import("./lockfile.ts").PluginLockEntry
  >
> {
  const readLock = dependencies.readLock ?? readInstallState;
  const lock = await readLock(resolveScope(options), dependencies.lockEnvironment);
  const reconciliation = await reconcileLock(lock, dependencies.lockEnvironment);
  const statusByPlugin = pluginReconcileStatus(reconciliation);
  return Object.entries(lock.plugins)
    .map(([name, entry]) => ({
      name,
      ...entry,
      agentNames: pluginAgentNames(entry),
      agentStatus: agentReconcileStatus(name, entry, reconciliation),
      skills: pluginSkillNames(entry),
      status: statusByPlugin.get(name) ?? ("" as const),
    }))
    .sort((left, right) => left.name.localeCompare(right.name));
}

/**
 * Whether a plugin pin moved or tracked files drifted.
 */
async function pluginNeedsRefresh(
  pluginId: string,
  entry: import("./lockfile.ts").PluginLockEntry,
  scope: "global" | "project",
  vendors: SourceVendor[],
  dependencies: { lockEnvironment?: Parameters<typeof reconcileLock>[1] },
): Promise<boolean> {
  const expectedSha = sourceSha(entry.vendor, entry.sha, vendors);
  const baked = entry.vendor === "lgtm-hq" ? null : await loadBakedPlugin(pluginId);
  const expectedVersion =
    entry.vendor === "lgtm-hq" ? getPackageVersion() : (baked?.version ?? expectedSha);
  if (
    entry.sha !== expectedSha ||
    entry.version !== expectedVersion ||
    isDeclaredSourceMove(entry, vendors)
  ) {
    return true;
  }
  const reconciliation = await reconcileLock(
    {
      gatewayVersion: "",
      plugins: { [pluginId]: entry },
      scope,
      version: LOCKFILE_VERSION,
    },
    dependencies.lockEnvironment,
  );
  return reconciliation.missing.length > 0 || reconciliation.modified.length > 0;
}

/**
 * Select named plugin entries, or every entry when no names were provided.
 *
 * @throws {Error} When a requested plugin is not lock-managed.
 */
async function selectPlugins(
  plugins: Record<string, import("./lockfile.ts").PluginLockEntry>,
  names: string[],
  command: "remove" | "update",
): Promise<Record<string, import("./lockfile.ts").PluginLockEntry>> {
  if (names.length === 0) {
    return plugins;
  }
  const missing = names.find((name) => !Object.hasOwn(plugins, name));
  if (missing !== undefined) {
    throw new Error(unknownBundleMessage(missing, await loadBundles(), command));
  }
  return Object.fromEntries(names.map((name) => [name, plugins[name]!]));
}

/**
 * The named plugins that are recorded (unknown names are reported later).
 */
function pickPlugins(
  plugins: Record<string, import("./lockfile.ts").PluginLockEntry>,
  names: string[],
): Record<string, import("./lockfile.ts").PluginLockEntry> {
  return Object.fromEntries(
    names.filter((name) => Object.hasOwn(plugins, name)).map((name) => [name, plugins[name]!]),
  );
}

/** Registry fields the update path reads for a vendor. */
type SourceVendor = Pick<VendorRecord, "id" | "movedFrom" | "repo" | "sha">;

/**
 * Whether a saved repo is a source move the registry declares for its vendor.
 *
 * True only when the vendor lists the saved repo in `movedFrom` and its current
 * repo differs. Every other mismatch is not a migration.
 */
function isDeclaredSourceMove(
  entry: import("./lockfile.ts").PluginLockEntry,
  vendors: SourceVendor[],
): boolean {
  const vendor = vendors.find((candidate) => candidate.id === entry.vendor);
  return Boolean(vendor && entry.repo !== vendor.repo && isMovedFromRepo(vendor, entry.repo));
}

/**
 * Resolve a vendor entry to its current registry pin (validation only now:
 * managed updates explode the baked tree and never fetch this source).
 *
 * A saved repo that differs from the registry's is accepted only when the
 * vendor declares it in `movedFrom` (an explicit source move); the caller then
 * rewrites the saved repo to the current one.
 *
 * @throws {PluginNotRefreshableError} When a lock entry's vendor has been removed
 *   from the registry or its saved repo is neither the registry's nor a declared
 *   previous source.
 */
function resolveVendorSource(
  entry: import("./lockfile.ts").PluginLockEntry,
  vendors: SourceVendor[],
  pluginId?: string,
): string {
  const vendor = vendors.find((candidate) => candidate.id === entry.vendor);
  if (!vendor || (vendor.repo !== entry.repo && !isDeclaredSourceMove(entry, vendors))) {
    throw new PluginNotRefreshableError(
      `Vendor is no longer available in the gateway registry: ${entry.vendor}`,
      pluginId,
    );
  }
  return `${vendor.repo}@${vendor.sha}`;
}

/**
 * Repo to save for an updated entry: the vendor's current repo after a declared
 * source move, otherwise the repo already saved.
 */
function sourceRepo(
  entry: import("./lockfile.ts").PluginLockEntry,
  vendors: SourceVendor[],
): string {
  const vendor = vendors.find((candidate) => candidate.id === entry.vendor);
  return vendor && isDeclaredSourceMove(entry, vendors) ? vendor.repo : entry.repo;
}

/**
 * Hash-verified delete of skills that left the catalog since the last commit.
 *
 * Runs inside the update transaction with journaled `removeFile`/`removeDir`,
 * so a later failure restores every removed path from its preimage.
 *
 * Exported for tests.
 */
export async function removeStalePluginSkills(
  pluginId: string,
  entry: import("./lockfile.ts").PluginLockEntry,
  currentSkills: string[],
  io: {
    catalogSkills?: Record<string, string[]>;
    pluginId?: string;
    hash: typeof hashFile;
    lock?: import("./lockfile.ts").GatewayLock;
    removeDir: typeof rmdir;
    removeFile: typeof unlink;
    warn: (message: string) => void;
    /** Destination a skill was installed under on a host (its receipt alias). */
    destinationOf?: (agent: string, skill: string) => string;
  },
): Promise<void> {
  const current = new Set(currentSkills);
  const staleNames = pluginSkillNames(entry).filter((name) => !current.has(name));
  if (staleNames.length === 0) {
    return;
  }
  const destinationOf = io.destinationOf ?? ((_agent: string, skill: string) => skill);
  const keepDest = (dest: string | null, relative: string) =>
    Boolean(
      dest &&
      io.lock &&
      otherPluginsKeepStaleDest(
        pluginId,
        dest,
        [...skillNamesFromFiles({ [relative]: "" })][0] ?? "",
        io.lock,
        io.catalogSkills ?? {},
      ),
    );
  const stale = {
    ...entry,
    skills: staleNames,
    agents: Object.fromEntries(
      Object.entries(entry.agents).map(([agent, install]) => [
        agent,
        {
          ...install,
          files: Object.fromEntries(
            Object.entries(install.files).filter(([relative]) => {
              // A renamed skill's files sit under its recorded destination.
              const staleDests = staleNames.map((name) => destinationOf(agent, name));
              if (!skillNamesBelongTo(relative, staleDests)) {
                return false;
              }
              return !keepDest(staleSkillDestPath(install.root, relative), relative);
            }),
          ),
        },
      ]),
    ),
  };
  const explodeFiles = explodeTrackedFiles(stale);
  if (explodeFiles.length > 0) {
    await removeExplodedFiles({
      files: explodeFiles,
      hash: io.hash,
      pluginId,
      removeDir: io.removeDir,
      removeFile: io.removeFile,
      warn: io.warn,
    });
  }
  const classified = await classifyPluginFiles(pluginId, stale, { hash: io.hash, warn: io.warn });
  await deleteVerifiedFiles(classified.verified, {
    modifiedSkills: classified.modifiedSkills,
    removeDir: io.removeDir,
    removeFile: io.removeFile,
  });
}

/**
 * Current catalog skill names for a plugin, falling back to lock membership.
 *
 * First-party bundle ids and vendor plugin ids rematerialize from the baked
 * catalog. Leftover per-skill lock entries keep their tracked names.
 */
async function currentPluginSkills(
  pluginId: string,
  entry: import("./lockfile.ts").PluginLockEntry,
): Promise<string[]> {
  if (entry.vendor === "lgtm-hq") {
    const bundles = await loadBundles();
    const bundle = bundles.groups[pluginId];
    if (bundle) {
      return [...bundle.skills];
    }
  }
  const baked = await loadBakedPlugin(pluginId);
  if (baked && baked.vendor === entry.vendor) {
    return [...baked.skills];
  }
  if (pluginId === entry.vendor) {
    const index = await loadVendorIndex(entry.vendor);
    return index.skills.map((skill) => skill.name);
  }
  return pluginSkillNames(entry);
}

/**
 * File-mode hosts where a package still has live role state: a role entry
 * the receipt gives it that exists, or a marker block it owns in a shared
 * file that exists.
 */
export async function liveRoleHosts(
  pluginId: string,
  entry: import("./lockfile.ts").PluginLockEntry,
  receipt: Receipt | null,
  scope: "global" | "project",
  environment: { cwd?: string; home?: string },
  probe: (path: string) => Promise<unknown> = lstat,
): Promise<Set<string>> {
  const hosts = new Set<string>();
  if (!receipt) {
    return hosts;
  }
  const mode = fileModeFor(scopeFromState(scope));
  const base = resolve(
    scope === "project" ? (environment.cwd ?? process.cwd()) : (environment.home ?? homedir()),
  );
  // Absent (ENOENT, ENOTDIR) is no role state; any other error (EACCES,
  // EIO) stops the update rather than dropping the package's ownership.
  const live = async (path: string) =>
    (await probe(path).catch((error: unknown) => {
      const code = error && typeof error === "object" && "code" in error ? error.code : null;
      if (code === "ENOENT" || code === "ENOTDIR") {
        return null;
      }
      throw error;
    })) !== null;
  for (const host of Object.keys(entry.agents)) {
    if (agentProjector(entry, host) !== PROJECTOR_EXPLODE) {
      continue;
    }
    const dirs = new Set(roleEntryDirs(scopeFromState(scope), base, [], host));
    const owned = Object.entries(receipt.paths).filter(
      ([path, record]) => record.owner === pluginId && dirs.has(dirname(path)),
    );
    // Only this host's shared files, and only the block this package owns
    // in them: a block removed by hand no longer counts, whatever else the
    // file still holds.
    const shared = new Set(roleSharedFiles(host, mode, base));
    const blocks = Object.entries(receipt.configKeys).flatMap(([key, record]) => {
      const block = parseMarkerConfigKey(key);
      return block && record.owner === pluginId && shared.has(block.path) ? [block] : [];
    });
    const roles = recordedFileRoles(host, mode, base, pluginId, receipt);
    if (roles.length === 0) {
      continue;
    }
    for (const [path] of owned) {
      if (await live(path)) {
        hosts.add(host);
        break;
      }
    }
    for (const block of hosts.has(host) ? [] : blocks) {
      if (await hasMarkerBlock(block.path, block.key)) {
        hosts.add(host);
        break;
      }
    }
  }
  return hosts;
}

/**
 * Role types a package keeps through a refresh: the projected roles its
 * receipt records entries or marker blocks for, on its file-mode hosts and
 * inside its native plugin trees.
 */
function retainedRoles(
  pluginId: string,
  entry: import("./lockfile.ts").PluginLockEntry,
  receipt: Receipt | null,
  scope: "global" | "project",
  environment: { cwd?: string; home?: string },
): string[] {
  if (!receipt) {
    return [];
  }
  const roles = new Set<string>();
  const mode = fileModeFor(scopeFromState(scope));
  const base = resolve(
    scope === "project" ? (environment.cwd ?? process.cwd()) : (environment.home ?? homedir()),
  );
  for (const [host, install] of Object.entries(entry.agents)) {
    if (agentProjector(entry, host) === PROJECTOR_EXPLODE) {
      for (const role of recordedFileRoles(host, mode, base, pluginId, receipt)) {
        roles.add(role);
      }
      continue;
    }
    for (const role of nativeRoleEntryRoles(host, scopeFromState(scope), install.root)) {
      if (
        Object.entries(receipt.paths).some(
          ([path, owned]) => owned.owner === pluginId && dirname(path) === role.dir,
        )
      ) {
        roles.add(role.role);
      }
    }
  }
  return [...roles].sort();
}

/**
 * Whether `path` holds the managed block for `key`. A file with unbalanced
 * or repeated markers counts as holding it, so a damaged file never makes a
 * package look removed.
 *
 * @throws {Error} When the file exists but cannot be read or is not UTF-8.
 */
async function hasMarkerBlock(path: string, key: string): Promise<boolean> {
  // A missing file reads as null; an unreadable or undecodable one throws
  // and stops the update before anything commits, rather than reading as
  // "removed" and dropping the package's ownership of a live block.
  const read = await readShared(nodeReadOnlyFs, path, "utf8");
  if (read === null) {
    return false;
  }
  try {
    return findMarkerBlock(read.text, key) !== null;
  } catch {
    return true;
  }
}

/**
 * Rebuild an entry's tracked files for the current plugin skill list.
 */
async function rematerializePluginFiles(
  entry: import("./lockfile.ts").PluginLockEntry,
  skillNames: string[],
  hash: typeof hashFile,
  owned: Record<string, { root: string; files: Record<string, string> }>,
  roleHosts: ReadonlySet<string> = new Set(),
  registrations: Record<string, CliRegistration> = {},
): Promise<import("./lockfile.ts").PluginLockEntry> {
  const current = new Set(skillNames);
  const agents: Record<string, import("./lockfile.ts").AgentInstall> = {};
  for (const [agent, install] of Object.entries(entry.agents)) {
    const projector = agentProjector(entry, agent);
    if (projector === PROJECTOR_EXPLODE) {
      // Ownership comes from the plan's claims; skipped dests keep prior ownership.
      const claimed = owned[agent]?.files;
      if (claimed && Object.keys(claimed).length > 0) {
        agents[agent] = { ...install, files: claimed };
        continue;
      }
      const retained: Record<string, string> = {};
      for (const [relative, digest] of Object.entries(install.files)) {
        if (current.has(relative.split("/")[0]!)) {
          retained[relative] = digest;
        }
      }
      // A host that still holds this package's role entries keeps its record.
      if (Object.keys(retained).length > 0 || roleHosts.has(agent)) {
        agents[agent] = { ...install, files: retained };
      }
      continue;
    }
    if (projector === PROJECTOR_NATIVE && nativeRoute(agent)?.kind === "tree") {
      agents[agent] = {
        ...install,
        files: ownedPluginTreeFiles(
          owned[agent]?.files ?? {},
          skillNames,
          // The plan's own writes: exactly the manifests this refresh created.
          Object.keys(owned[agent]?.files ?? {}),
        ),
        root: owned[agent]?.root ?? install.root,
      };
      continue;
    }
    if (isCliOwnedNativeInstall(install, entry.projector)) {
      agents[agent] = {
        ...install,
        files: Object.fromEntries(skillNames.map((name) => [`${name}/SKILL.md`, ""])),
        // The refreshed plan's registration replaces the old pin whole.
        ...cliRecordFields(registrations[agent]),
      };
      continue;
    }
    const files: Record<string, string> = {};
    for (const relative of Object.keys(install.files)) {
      const name = relative.split("/")[0];
      if (!current.has(name!)) {
        continue;
      }
      try {
        files[relative] = await hash(join(install.root, relative));
      } catch (error) {
        if (!isAbsentFsError(error)) {
          throw error;
        }
        files[relative] = "";
      }
    }
    for (const name of skillNames) {
      const relative = `${name}/SKILL.md`;
      if (relative in files) {
        continue;
      }
      try {
        files[relative] = await hash(join(install.root, relative));
      } catch (error) {
        if (!isAbsentFsError(error)) {
          throw error;
        }
        files[relative] = "";
      }
    }
    agents[agent] = { ...install, files };
  }
  return { ...entry, agents };
}

/**
 * Resolve the replacement SHA or first-party tag for a refreshed entry.
 */
function sourceSha(vendor: string, currentSha: string, vendors: SourceVendor[]): string {
  if (vendor === "lgtm-hq") {
    return `v${getPackageVersion()}`;
  }
  return vendors.find((candidate) => candidate.id === vendor)?.sha ?? currentSha;
}

/**
 * Dest skill directory for a tracked relative path.
 *
 * Exploded installs use ``<skill>/...``. Native plugin trees use
 * ``skills/<skill>/...``.
 */
function staleSkillDestPath(root: string, relative: string): string | null {
  const parts = relative.split("/");
  if (parts[0] === ".claude-plugin" || parts[0] === ".cursor-plugin") {
    return null;
  }
  if (parts[0] === "skills" && parts[1]) {
    return join(root, "skills", parts[1]);
  }
  if (parts[0]) {
    return join(root, parts[0]);
  }
  return null;
}

/**
 * Whether another lock plugin still catalogs this skill at the same dest root.
 *
 * A skill-move in one update must not let the retiring plugin unlink a dest
 * the surviving plugin skipped or still catalogs.
 */
function otherPluginsKeepStaleDest(
  pluginId: string,
  dest: string,
  skillName: string,
  lock: import("./lockfile.ts").GatewayLock,
  catalogSkills: Record<string, string[]>,
): boolean {
  if (!skillName) {
    return false;
  }
  for (const [otherId, other] of Object.entries(lock.plugins ?? {})) {
    if (otherId === pluginId) {
      continue;
    }
    const names = catalogSkills[otherId] ?? pluginSkillNames(other);
    if (!names.includes(skillName)) {
      continue;
    }
    for (const install of Object.values(other.agents ?? {})) {
      if (isCliOwnedNativeInstall(install, other.projector)) {
        continue;
      }
      if (typeof install.root !== "string" || install.root.startsWith("cli:")) {
        continue;
      }
      if (
        dest === join(install.root, skillName) ||
        dest === join(install.root, "skills", skillName)
      ) {
        return true;
      }
    }
  }
  return false;
}

/**
 * Lock-owned explode files for hash-verified dest unlink.
 */
function explodeTrackedFiles(
  entry: import("./lockfile.ts").PluginLockEntry,
): Array<{ absolute: string; digest: string; relative: string; root: string }> {
  const files: Array<{ absolute: string; digest: string; relative: string; root: string }> = [];
  for (const [agent, install] of Object.entries(entry.agents)) {
    if (agentProjector(entry, agent) !== PROJECTOR_EXPLODE) {
      continue;
    }
    for (const [relative, digest] of Object.entries(install.files)) {
      files.push({
        absolute: resolveTrackedPath(install.root, relative),
        digest,
        relative,
        root: install.root,
      });
    }
  }
  return files;
}

/**
 * Classify tracked files before any delete so modified paths stay on disk.
 */
async function classifyPluginFiles(
  pluginId: string,
  entry: import("./lockfile.ts").PluginLockEntry,
  io: {
    hash: typeof hashFile;
    warn: (message: string) => void;
  },
): Promise<{
  modified: boolean;
  modifiedSkills: Set<string>;
  removableSkills: string[];
  verified: Array<{ absolute: string; relative: string; root: string }>;
}> {
  const modifiedSkills: Set<string> = new Set();

  const verified: Array<{ absolute: string; relative: string; root: string }> = [];
  for (const [agent, install] of Object.entries(entry.agents)) {
    if (isCliOwnedNativeInstall(install, entry.projector)) {
      continue;
    }
    if (agentProjector(entry, agent) === PROJECTOR_EXPLODE) {
      continue;
    }
    for (const [relative, digest] of Object.entries(install.files)) {
      const absolute = resolveTrackedPath(install.root, relative);
      try {
        const current = await hashLockEntryPath(absolute, io.hash);
        if (current !== digest) {
          io.warn(`left modified ${pluginId} file ${relative}`);
          for (const skillName of skillNamesFromFiles({ [relative]: digest })) {
            modifiedSkills.add(skillName);
          }
          continue;
        }
        verified.push({ absolute, relative, root: install.root });
      } catch (error) {
        if (isAbsentFsError(error)) {
          continue;
        }
        throw error;
      }
    }
  }
  return {
    modified: modifiedSkills.size > 0,
    modifiedSkills,
    removableSkills: pluginSkillNames(entry).filter((name) => !modifiedSkills.has(name)),
    verified,
  };
}

/**
 * Unlink hash-matching files and prune empty directory trees.
 */
async function deleteVerifiedFiles(
  verified: Array<{ absolute: string; relative?: string; root: string }>,
  io: {
    modifiedSkills?: Set<string>;
    removeDir: typeof rmdir;
    removeFile: typeof unlink;
  },
): Promise<void> {
  const skillDirs = new Map<string, string>();

  const skipSkillDirs: Set<string> = new Set();
  const modifiedSkills = io.modifiedSkills ?? new Set();
  for (const file of verified) {
    const skillName = (file.relative ?? "").split("/")[0];
    const skillDir = skillName ? join(file.root, skillName) : "";
    if (skillDir && !skipSkillDirs.has(skillDir)) {
      if (modifiedSkills.has(skillName!) && (await destSkillIsSymlink(skillDir))) {
        skipSkillDirs.add(skillDir);
        continue;
      }
      if (await unlinkDestSkillSymlink(skillDir, io.removeFile)) {
        skipSkillDirs.add(skillDir);
        continue;
      }
    }
    if (skillDir && skipSkillDirs.has(skillDir)) {
      continue;
    }
    try {
      await io.removeFile(file.absolute);
      if (skillDir) {
        skillDirs.set(skillDir, file.root);
      }
      await pruneEmptyAncestors(dirname(file.absolute), file.root, io.removeDir);
    } catch (error) {
      if (isAbsentFsError(error)) {
        continue;
      }
      throw error;
    }
  }
  for (const [skillDir, root] of skillDirs) {
    await pruneEmptyDirTrees(skillDir, root, {
      readDir: (dir) => readdir(dir, { withFileTypes: true }),
      removeDir: io.removeDir,
    });
  }
}

/**
 * Whether an fs failure means the path is already gone.
 */
function isAbsentFsError(error: unknown): boolean {
  return Boolean(error && typeof error === "object" && "code" in error && error.code === "ENOENT");
}

/**
 * Per-agent reconcile annotation for one plugin.
 */
function agentReconcileStatus(
  pluginId: string,
  entry: import("./lockfile.ts").PluginLockEntry,
  reconciliation: import("./lockfile.ts").ReconcileResult,
): Record<string, "" | "MISSING" | "MODIFIED"> {
  const status: Record<string, "" | "MISSING" | "MODIFIED"> = {};
  for (const agent of pluginAgentNames(entry)) {
    status[agent] = "";
  }
  for (const item of reconciliation.modified) {
    if (item.pluginId === pluginId) {
      status[item.agent] = "MODIFIED";
    }
  }
  for (const item of reconciliation.missing) {
    if (item.pluginId === pluginId) {
      status[item.agent] = "MISSING";
    }
  }
  return status;
}

/**
 * Collapse per-agent reconcile results into a plugin-level list annotation.
 *
 * Missing outranks modified so a partially absent plugin is not listed as healthy.
 */
function pluginReconcileStatus(
  reconciliation: import("./lockfile.ts").ReconcileResult,
): Map<string, "MISSING" | "MODIFIED"> {
  const status: Map<string, "MISSING" | "MODIFIED"> = new Map<string, "MISSING" | "MODIFIED">();
  for (const item of reconciliation.modified) {
    status.set(item.pluginId, "MODIFIED");
  }
  for (const item of reconciliation.missing) {
    status.set(item.pluginId, "MISSING");
  }
  return status;
}

/**
 * Split a lock entry's agents by owning projector and native route kind.
 */
function partitionLockedLanes(entry: import("./lockfile.ts").PluginLockEntry): {
  cliNative: string[];
  treeNative: string[];
  explode: string[];
} {
  const explode = [];
  const treeNative = [];
  const cliNative = [];
  for (const agent of pluginAgentNames(entry)) {
    const projector = agentProjector(entry, agent);
    if (projector === PROJECTOR_EXPLODE) {
      explode.push(agent);
    } else if (nativeRoute(agent)?.kind === "tree") {
      treeNative.push(agent);
    } else {
      cliNative.push(agent);
    }
  }
  return { cliNative, treeNative, explode };
}

/**
 * Whether a tracked relative path belongs to one of the named skills.
 */
function skillNamesBelongTo(relative: string, names: string[]): boolean {
  const wanted = new Set(names);
  for (const name of skillNamesFromFiles({ [relative]: "" })) {
    if (wanted.has(name)) {
      return true;
    }
  }
  return false;
}

/**
 * Composition for re-delivering a locked plugin to every host it records.
 *
 * Explode lanes take the baked vendor tree or the catalog checkout; native
 * lanes need the catalog checkout (first-party only) and never fall back to a
 * remote marketplace.
 *
 * @throws {Error} When a lane has no local source.
 */
async function updateComposition(
  pluginId: string,
  entry: import("./lockfile.ts").PluginLockEntry,
  skills: string[],
  context: {
    dependencies: {
      lockEnvironment?: Parameters<typeof reconcileLock>[1];
      sourceRoot?: string | null;
      sourceSkills?: Record<string, string>;
      storeRoot?: string;
    };
    lock: import("./lockfile.ts").GatewayLock;
    scope: "global" | "project";
  },
): Promise<import("./install-plan.ts").InstallComposition> {
  const { dependencies, scope } = context;
  const lanes = partitionLockedLanes(entry);
  const environment = dependencies.lockEnvironment ?? {};
  const catalogRoot =
    dependencies.sourceRoot !== undefined
      ? dependencies.sourceRoot
      : findCatalogSourceRoot(environment.cwd ?? process.cwd());
  // Any baked tree wins over the checkout, first-party included, so an update
  // run from an installed package still finds its local source.
  const baked = await loadBakedPlugin(pluginId);
  const explode =
    lanes.explode.length === 0
      ? null
      : resolveExplodeSourceSkills(
          skills,
          dependencies,
          baked ? baked.pluginRoot : entry.vendor === "lgtm-hq" ? catalogRoot : null,
        );
  if (lanes.explode.length > 0 && !explode) {
    // Managed updates never hand off to the unmanaged skills CLI.
    throw new Error(unmanagedRequiredMessage(pluginId));
  }
  let native: Record<string, string> | null = null;
  if (lanes.treeNative.length > 0 || lanes.cliNative.length > 0) {
    if (entry.vendor !== "lgtm-hq") {
      throw new Error("Native delivery is first-party only");
    }
    native = resolveExplodeSourceSkills(skills, dependencies, catalogRoot);
    if (!native && lanes.treeNative.length > 0) {
      throw new Error(
        "Native Cursor projector requires a catalog checkout (skills/ + " +
          ".claude-plugin/marketplace.json). Run update from the ai-skills " +
          "repository, or remove and reinstall with --projector explode.",
      );
    }
    if (!native) {
      throw new Error(
        `Native ${lanes.cliNative.join(", ")} update of ${pluginId} requires a locally ` +
          "rendered artifact (a catalog checkout with skills/); the remote marketplace is " +
          "never used. Run update from the ai-skills repository.",
      );
    }
  }
  const bundles = await loadBundles();
  return {
    copy: false,
    description: baked?.description ?? bundles.groups[pluginId]?.description ?? pluginId,
    destRoots: allAgentSkillRoots(scope, environment, context.lock),
    env: {
      cwd: environment.cwd ?? process.cwd(),
      home: environment.home ?? homedir(),
    },
    existing: entry,
    lanes,
    pluginId,
    retainStoreSkills: [...otherPluginSkillNames(context.lock, pluginId)],
    scope,
    skills,
    sources: { explode, native },
    storeRoot: dependencies.storeRoot ?? defaultStoreRoot(scope, environment),
    version: entry.vendor === "lgtm-hq" ? getPackageVersion() : (baked?.version ?? entry.sha),
  };
}
