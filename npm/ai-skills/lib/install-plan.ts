import { basename, dirname, join, resolve, sep } from "node:path";

import { readDoctorCache } from "./doctor.ts";
import { ADAPTERS, adapterFor, assertBuiltinPlan } from "./adapters/index.ts";
import { recordedMarketplace } from "./adapters/hosts.ts";
import { migrationSteps, nativeRecordRefusal } from "./adapters/shared/cli-registrations.ts";
import { nodeReadOnlyFs, sha256 } from "./adapters/fs.ts";
import { ENVELOPE_ROLE_DIRS, recordedFileRoles } from "./adapters/roles.ts";
import { isProjectedRole } from "./roles/cells.ts";
import { destUsesCopyMaterialization } from "./adapters/shared/skill-explode.ts";
import type {
  AdapterId,
  AdapterPlan,
  KeptItem,
  KeptSet,
  Mode,
  Op,
  PlanInput,
  ProjectionAcceptance,
  ReadOnlyFs,
  RepoContext,
  Role,
} from "./adapters/types.ts";
import {
  agentProjector,
  agentSkillsRoot,
  PROJECTOR_EXPLODE,
  PROJECTOR_NATIVE,
  skillNamesFromFiles,
} from "./lockfile.ts";
import type { PluginLockEntry } from "./lockfile.ts";
import type { Receipt } from "./journal/receipts.ts";
import {
  blockHash,
  carryCreated,
  MARKER_KEY_PREFIX,
  markerBody,
  markerConfigKey,
} from "./modes/marker-block.ts";
import { aliasKey, fileModeFor, scopeFromState } from "./modes/plan.ts";
import type { Projector } from "./modes/plan.ts";
import { finalizeRepoPlans } from "./modes/repo.ts";

/**
 * Everything an install decided before its first write: the lanes, the kept
 * set's local sources and the roots each adapter plans against.
 */
export interface InstallComposition {
  copy: boolean;
  description: string;
  destRoots: string[];
  env: { cwd: string; home: string };
  existing: PluginLockEntry | undefined;
  lanes: { cliNative: string[]; explode: string[]; treeNative: string[] };
  pluginId: string;
  retainStoreSkills: string[];
  scope: "global" | "project";
  skills: string[];
  sources: { explode: Record<string, string> | null; native: Record<string, string> | null };
  storeRoot: string;
  version: string;
  /** Project scope: the repository read before planning (null outside a git work tree). */
  repo?: RepoContext | null;
  /**
   * The scope's receipt (read without the write lock for dry runs), so a dry
   * run and the install plan against the same ownership, aliases and blocks.
   */
  receipt?: Pick<
    Receipt,
    "aliases" | "configKeys" | "paths" | "projections" | "registrations"
  > | null;
  /**
   * Project scope: the root the state session validated and pinned. Native
   * host commands run only there (#584).
   */
  projectRoot?: { cwd: string; identity: string };
  /**
   * Marketplace adds the gateway ran in this scope, even in transactions
   * that were later compensated or rolled back (`readMarketplaceAdds`).
   */
  marketplaceAdds?: string[][];
  /** `--allow-marker-block`. */
  allowMarkerBlock?: boolean;
  /** Publisher of the plugin, for qualified capability IDs. */
  publisher?: string;
  /**
   * Kept capabilities of the projected roles, with local sources. File lanes
   * plan one extra plan per role; native lanes place them in the envelope.
   * Omitted, the role inventory is unavailable and installed role entries
   * (and their records) are left as they are; an empty list retires them.
   */
  items?: KeptItem[];
  policy?: import("./policy/merge.ts").Policy;
  configRules?: unknown[];
  /** Accepted semantic losses (`overrides.projection`). */
  projection?: ProjectionAcceptance[];
}

/**
 * Plan options every lane shares, derived from the receipt and records.
 */
function receiptOptions(composition: InstallComposition): PlanInput["options"] {
  const receipt = composition.receipt ?? null;
  const markerBlocks = Object.fromEntries(
    Object.entries(receipt?.configKeys ?? {}).flatMap(([key, owned]) =>
      key.startsWith(MARKER_KEY_PREFIX) ? [[key, owned.hash]] : [],
    ),
  );
  const ownSkills = Object.values(composition.existing?.agents ?? {}).flatMap((install) =>
    install.projector === PROJECTOR_NATIVE ? [] : [...skillNamesFromFiles(install.files)],
  );
  return {
    aliases: { ...receipt?.aliases },
    ...(composition.policy ? { policy: composition.policy } : {}),
    claims: Object.values(receipt?.configKeys ?? {}).flatMap((entry) =>
      entry.claim ? [entry.claim] : [],
    ),
    configRules: composition.configRules ?? [],
    ...(composition.allowMarkerBlock ? { allowMarkerBlock: true } : {}),
    ...(receipt
      ? {
          ownedHashes: Object.fromEntries(
            Object.entries(receipt.paths).map(([path, owned]) => [path, owned.hash]),
          ),
          // Converted role entries are replaced or retired only by their owner.
          ownerOf: Object.fromEntries(
            Object.entries(receipt.paths).map(([path, owned]) => [path, owned.owner]),
          ),
        }
      : {}),
    markerBlocks,
    ...(composition.projectRoot ? { projectRoot: composition.projectRoot } : {}),
    registrations: [
      ...(receipt?.registrations ?? []).map((registration) => registration.argv),
      ...(composition.marketplaceAdds ?? []),
    ],
    createdShared: Object.entries(receipt?.configKeys ?? {}).flatMap(([key, owned]) =>
      key.startsWith(MARKER_KEY_PREFIX) && owned.created ? [key] : [],
    ),
    ...(composition.projection?.length ? { projection: composition.projection } : {}),
    // With a receipt, store ownership is the receipt's owned paths only: a
    // host link to a store directory does not make it ours (an identical
    // store found in place stays unclaimed). Legacy locks have no paths, so
    // their records stand in.
    storeSkills: receipt ? [] : [...new Set([...composition.retainStoreSkills, ...ownSkills])],
  };
}

/**
 * Compose every lane's adapter plan without writing or executing anything.
 *
 * `install --dry-run` prints this. Each plan is validated against its
 * adapter's registered contract.
 */
export async function composeInstallPlans(
  composition: InstallComposition,
  fs: ReadOnlyFs = nodeReadOnlyFs,
  options: { finalize?: boolean } = {},
): Promise<AdapterPlan[]> {
  const plans: AdapterPlan[] = [];
  const explodeRoots = composition.lanes.explode.map((agent) =>
    resolve(agentSkillsRoot(composition.scope, agent, composition.env)),
  );
  // The shared store is written once per transaction, by the first lane that
  // plans it, as the explode engine does for all of its agents at once.
  const storeRoot = resolve(composition.storeRoot);
  const plannedStores = new Set<string>();
  for (const agent of composition.lanes.explode) {
    const root = agentSkillsRoot(composition.scope, agent, composition.env);
    const owned = ownedSkills(composition.existing, agent);
    const copy =
      composition.copy ||
      (await destUsesCopyMaterialization(root, [...new Set([...composition.skills, ...owned])]));
    const plan = await planLane(composition, agent, PROJECTOR_EXPLODE, fs, {
      copy,
      // Dests of this transaction's other explode lanes are relinked with it.
      destRoots: composition.destRoots.filter(
        (candidate) =>
          resolve(candidate) === resolve(root) || !explodeRoots.includes(resolve(candidate)),
      ),
      retainStoreSkills: composition.retainStoreSkills,
      storeRoot: composition.storeRoot,
    });
    const touched = new Set<string>();
    plan.ops = plan.ops.filter((op) => {
      const store = op.kind === "host-exec" ? null : storeSkillDir(storeRoot, op.path);
      if (store === null) {
        return true;
      }
      touched.add(store);
      return !plannedStores.has(store);
    });
    for (const store of touched) {
      plannedStores.add(store);
    }
    plans.push(plan);
    // Other roles land through their projections, one plan per role: every
    // kept role, and with a complete inventory every role this package has
    // entries for, so dropped capabilities retire.
    for (const role of laneRoles(composition, agent)) {
      plans.push(await planLane(composition, agent, PROJECTOR_EXPLODE, fs, {}, role));
    }
  }
  for (const agent of [...composition.lanes.treeNative, ...composition.lanes.cliNative]) {
    plans.push(
      await planLane(composition, agent, PROJECTOR_NATIVE, fs, {
        replace: lockedNative(composition.existing, agent),
      }),
    );
    // A cutover from file delivery: the standalone role entries this package
    // installed for the host retire (hash-checked), since the plugin tree now
    // carries its roles. Only with a complete inventory.
    if (composition.items !== undefined) {
      // Role entries only: the skills travel in the native plan.
      const retiring = { ...composition, items: [], skills: [] };
      for (const role of laneRoles(retiring, agent)) {
        plans.push(await planLane(retiring, agent, PROJECTOR_EXPLODE, fs, {}, role));
      }
    }
  }
  assertDistinctRoleDestinations(plans);
  // One exclude edit and one edit per shared file for the whole transaction;
  // a caller composing several plugins into one transaction finalizes once.
  if (options.finalize !== false) {
    await finalizeRepoPlans(plans, fs);
  }
  return plans;
}

/**
 * Whether `path` is a role entry of a native plan: directly inside a role
 * directory of the plugin tree (`<plugin>/rules/x.mdc`), not a skill file.
 */
function isEnvelopeRoleEntry(plan: AdapterPlan, path: string): boolean {
  if (plan.mode !== "native-plugin" || plan.roots.length === 0) {
    return false;
  }
  const dir = dirname(path);
  const pluginDirs = [plan.roots[0]!, join(plan.roots[0]!, plan.pluginId)].map((root) =>
    resolve(root),
  );
  return (
    (ENVELOPE_ROLE_DIRS as readonly string[]).includes(basename(dir)) &&
    pluginDirs.includes(resolve(dirname(dir)))
  );
}

/**
 * Refuse two role entries of one transaction that land on the same file,
 * including names that differ only in case or Unicode normalization (one
 * file on a case-insensitive volume), before any op applies.
 *
 * @throws {Error} Naming both writers of the shared destination.
 */
export function assertDistinctRoleDestinations(plans: readonly AdapterPlan[]): void {
  const writers = new Map<string, string>();
  for (const plan of plans) {
    for (const op of plan.ops) {
      if (op.kind !== "write-file" || op.shared) {
        continue;
      }
      // Skill lanes may relink one shared store; role entries never share.
      if (plan.role === "skill" && !isEnvelopeRoleEntry(plan, op.path)) {
        continue;
      }
      const key = op.path.normalize("NFC").toLowerCase();
      const writer = `${plan.pluginId} on ${plan.host} (${op.path})`;
      const earlier = writers.get(key);
      if (earlier !== undefined && earlier !== writer) {
        throw new Error(
          `Destination collision: ${earlier} and ${writer} write the same file. ` +
            "Nothing was written.",
        );
      }
      writers.set(key, writer);
    }
  }
}

/**
 * Receipt aliases and marker-block keys after `plans` commit.
 *
 * Aliases are merged over the receipt's so a capability keeps its
 * destination on every update. A marker block is owned by key
 * (`marker:<file>#<package>`) with the hash of the body it writes.
 */
export function receiptDelivery(
  receipt: Pick<Receipt, "aliases" | "configKeys" | "projections"> | null,
  plans: AdapterPlan[],
): Pick<Receipt, "aliases" | "configKeys" | "projections"> {
  const aliases = { ...receipt?.aliases };
  const configKeys = { ...receipt?.configKeys };
  const projections = { ...receipt?.projections };
  // A plan replaces the records of the roles whose complete inventory it
  // judged for its package and host: a loss that no longer occurs is no
  // longer recorded. Roles it did not judge (an update without a role
  // inventory) keep their records, since their entries stay installed.
  for (const plan of plans) {
    const judged = new Set<string>(plan.inventory ?? [plan.role]);
    for (const [key, record] of Object.entries(projections)) {
      if (record.owner === plan.pluginId && record.host === plan.host && judged.has(record.role)) {
        delete projections[key];
      }
    }
  }
  for (const plan of plans) {
    for (const record of plan.projections ?? []) {
      if (record.state === "partial") {
        projections[aliasKey(record.owner, record.host, record.role, record.id)] = record;
      }
    }
  }
  for (const plan of plans) {
    Object.assign(aliases, plan.aliases ?? {});
    for (const edit of plan.configs ?? []) {
      for (const [key, entry] of Object.entries(configKeys))
        if (entry.claim?.file === edit.file) delete configKeys[key];
      for (const claim of edit.claims) {
        const key = "config:" + JSON.stringify([claim.file, ...claim.path]);
        configKeys[key] = { owner: claim.package, hash: claim.hash, claim };
      }
    }
    for (const block of plan.materialize?.blocks ?? []) {
      const key = markerConfigKey(block.path, block.key);
      if (block.body === null) {
        delete configKeys[key];
      } else {
        const created = Boolean(block.created) || Boolean(configKeys[key]?.created);
        configKeys[key] = {
          hash: blockHash(markerBody(block.body)),
          owner: plan.pluginId,
          ...(created ? { created: true as const } : {}),
        };
      }
    }
  }
  return { aliases, configKeys: carryCreated(receipt?.configKeys ?? {}, configKeys), projections };
}

/**
 * Fingerprint of each adapter's declared contract, for receipts.
 */
export function adapterFingerprints(plans: AdapterPlan[]): Partial<Record<AdapterId, string>> {
  const fingerprints: Partial<Record<AdapterId, string>> = {};
  for (const plan of plans) {
    const adapter = ADAPTERS.get(plan.adapter);
    if (!adapter) {
      continue;
    }
    fingerprints[plan.adapter] = sha256(
      JSON.stringify({
        hostExec: adapter.hostExec,
        hosts: adapter.hosts,
        id: adapter.id,
        modes: adapter.modes,
        opKinds: adapter.opKinds,
        recovery: adapter.recovery,
      }),
    );
  }
  return fingerprints;
}

/**
 * Host effects a plan cannot undo, disclosed before anything is applied.
 */
export function irreversibleEffects(plans: AdapterPlan[]): string[] {
  return plans.flatMap((plan) =>
    plan.ops.flatMap((op) =>
      op.kind === "host-exec" && op.compensate === null
        ? [`${op.argv.join(" ")} (${plan.adapter}: ${op.step})`]
        : [],
    ),
  );
}

/**
 * Store skill directory an op path falls in, or null outside the store.
 */
function storeSkillDir(storeRoot: string, path: string): string | null {
  const resolved = resolve(path);
  const prefix = storeRoot.endsWith(sep) ? storeRoot : `${storeRoot}${sep}`;
  if (!resolved.startsWith(prefix)) {
    return null;
  }
  const [skill] = resolved.slice(prefix.length).split(sep);
  return skill ? `${prefix}${skill}` : null;
}

/**
 * Doctor-cache capabilities without probing or writing (dry runs).
 */
export async function cachedCapabilities(
  agents: string[],
  existing: PluginLockEntry | undefined,
  provided: Record<string, Projector> = {},
  home: string,
): Promise<Record<string, Projector>> {
  const cache = await readDoctorCache({ home });
  const capabilities: Record<string, Projector> = { ...provided };
  for (const agent of agents) {
    const cached = cache.hosts[agent]?.capability?.capability;
    if (!capabilities[agent] && !existing?.agents?.[agent] && cached) {
      capabilities[agent] = cached;
    }
  }
  return capabilities;
}

/**
 * Deterministic text rendering of composed plans.
 *
 * Paths under the install's home or working directory print as `~` and `.`
 * so the output does not depend on the machine.
 */
export function formatPlans(plans: AdapterPlan[], env: { cwd: string; home: string }): string {
  const show = (path: string) => displayPath(path, env);
  const lines: string[] = [];
  for (const plan of plans) {
    const support = plan.support;
    lines.push(
      [
        "plan",
        plan.pluginId,
        plan.host,
        plan.adapter,
        plan.mode,
        plan.scope,
        `recovery=${plan.recovery}`,
        `support=${support.state}`,
      ].join("\t"),
    );
    lines.push(`roots\t${plan.roots.map(show).join(" ")}`);
    for (const deviation of support.deviations) {
      lines.push(`deviation\t${deviation.id}\t${deviation.issue}\t${deviation.detail}`);
    }
    for (const record of plan.projections ?? []) {
      for (const [kind, losses] of [
        ["accepted", record.accepted],
        ["narrowed", record.narrowed],
      ] as const) {
        for (const loss of losses) {
          lines.push(
            `projection\t${record.capability}\t${kind}\t${loss.field}\t${loss.from} -> ${loss.to}`,
          );
        }
      }
    }
    for (const note of plan.notes) {
      lines.push(`note\t${note}`);
    }
    for (const op of plan.ops) {
      lines.push(formatOp(op, show));
    }
  }
  return lines.join("\n");
}

function formatOp(op: Op, show: (path: string) => string): string {
  switch (op.kind) {
    case "mkdir":
      return `op\tmkdir\t${show(op.path)}`;
    case "write-file":
      return [
        `op\twrite-file\t${show(op.path)}\tsha256:${op.hash}`,
        // Only the execute bit is shown so output does not depend on umask.
        ...(op.mode !== undefined && op.mode & 0o111 ? ["executable"] : []),
      ].join("\t");
    case "symlink":
      return `op\tsymlink\t${show(op.path)}\t-> ${show(op.target)}`;
    case "remove-owned":
      return `op\tremove-owned\t${show(op.path)}\texpect:${op.expectHash}`;
    case "host-exec":
      return [
        "op",
        "host-exec",
        op.argv.map(show).join(" "),
        op.compensate ? `compensate: ${op.compensate.join(" ")}` : `irreversible: ${op.step}`,
      ].join("\t");
  }
}

function displayPath(path: string, env: { cwd: string; home: string }): string {
  for (const [base, label] of [
    [env.cwd, "."],
    [env.home, "~"],
  ] as const) {
    if (path === base) {
      return label;
    }
    if (path.startsWith(`${base}/`)) {
      return `${label}${path.slice(base.length)}`;
    }
  }
  return path;
}

/**
 * Roles one explode lane plans besides skills, sorted: every kept role, and
 * with a complete inventory every role the package has receipt entries for
 * on that host.
 */
function laneRoles(composition: InstallComposition, agent: string): Role[] {
  if (composition.items === undefined) {
    return [];
  }
  const mode = fileModeFor(scopeFromState(composition.scope));
  const base = mode === "repo-materialize" ? composition.env.cwd : composition.env.home;
  const recorded = recordedFileRoles(
    agent,
    mode,
    resolve(base),
    composition.pluginId,
    composition.receipt ?? null,
  );
  // Roles known only through a loss record (identical content found in place,
  // never claimed) are judged too, so their obsolete records clear.
  const configs: Role[] = Object.values(composition.receipt?.configKeys ?? {}).flatMap(
    ({ claim }) =>
      claim?.package === composition.pluginId && claim.host === agent
        ? [claim.path[0] === "hooks" ? ("lifecycle" as const) : ("integration" as const)]
        : [],
  );
  const audited = Object.values(composition.receipt?.projections ?? {}).flatMap((record) =>
    record.owner === composition.pluginId &&
    record.host === agent &&
    record.mode === mode &&
    isProjectedRole(record.role)
      ? [record.role]
      : [],
  );
  return [
    ...new Set([
      ...composition.items.map((item) => item.role),
      ...recorded,
      ...configs,
      ...audited,
    ]),
  ].sort();
}

async function planLane(
  composition: InstallComposition,
  agent: string,
  projector: Projector,
  fs: ReadOnlyFs,
  options: PlanInput["options"],
  role: Role = "skill",
): Promise<AdapterPlan> {
  const scope = scopeFromState(composition.scope);
  // Project-scope file delivery is repo-materialize (excluded unless the repo opts in).
  const mode: Mode = projector === PROJECTOR_EXPLODE ? fileModeFor(scope) : "native-plugin";
  const sources =
    projector === PROJECTOR_EXPLODE ? composition.sources.explode : composition.sources.native;
  // A locked native record whose registration cannot be delivered again at
  // this scope (legacy user-wide project record, unpinned shared
  // marketplace) is refused, never widened (#584).
  if (mode === "native-plugin" && composition.existing) {
    const refusal = await nativeRecordRefusal(
      composition.pluginId,
      agent,
      composition.existing,
      scope,
    );
    if (refusal) {
      throw new Error(refusal);
    }
  }
  const plan = await adapterFor(agent, mode).plan({
    env: composition.env,
    fs,
    host: agent,
    kept: keptSet(composition, sources ?? {}),
    mode,
    options: {
      ...options,
      ...receiptOptions(composition),
      ...(mode === "repo-materialize" ? { repo: composition.repo ?? null } : {}),
    },
    owned: role === "skill" ? ownedSkills(composition.existing, agent) : [],
    role,
    scope,
  });
  assertBuiltinPlan(plan);
  // A registration recorded under one marketplace is never silently moved to
  // another (the envelope directory, or a linked ancestor, now resolves
  // elsewhere): the old one would stay installed, untracked (#584).
  const locked = composition.existing?.agents?.[agent];
  if (
    plan.registration &&
    locked?.root.startsWith("cli:") &&
    recordedMarketplace(locked) !== plan.registration.marketplace
  ) {
    throw new Error(
      `${composition.pluginId} on ${agent} is registered from the marketplace ` +
        `"${recordedMarketplace(locked)}", but its envelope now resolves to ` +
        `"${plan.registration.marketplace}" (its directory or a linked ancestor moved). ` +
        (await migrationSteps(composition.pluginId, composition.existing!, scope)),
    );
  }
  return plan;
}

function keptSet(composition: InstallComposition, sources: Record<string, string>): KeptSet {
  return {
    description: composition.description,
    ...(composition.items === undefined ? {} : { items: composition.items }),
    pluginId: composition.pluginId,
    ...(composition.publisher === undefined ? {} : { publisher: composition.publisher }),
    skills: composition.skills.map((name) => {
      const source = sources[name];
      if (!source) {
        throw new Error(
          `No local source for skill ${JSON.stringify(name)} in ${composition.pluginId}`,
        );
      }
      return { name, source };
    }),
    version: composition.version,
  };
}

function ownedSkills(existing: PluginLockEntry | undefined, agent: string): string[] {
  return [...skillNamesFromFiles(existing?.agents?.[agent]?.files ?? {})];
}

function lockedNative(existing: PluginLockEntry | undefined, agent: string): boolean {
  return (
    Boolean(existing?.agents?.[agent]) && agentProjector(existing!, agent) === PROJECTOR_NATIVE
  );
}
