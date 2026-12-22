import { dirname, join, sep } from "node:path";

import { assertRealDirectories } from "../../journal/journal.ts";
import { verifyPlanOps } from "../execute.ts";
import { copyTreeOps, existsNoFollow, nullIfAbsent, ownedPathHash } from "../fs.ts";
import { findHost, hostIds } from "../hosts.ts";
import { routeGate, supportReport } from "../support.ts";
import type {
  AdapterPlan,
  DestinationAdapter,
  Mode,
  Op,
  PlanInput,
  SupportRequest,
} from "../types.ts";
import {
  CollisionError,
  createProjectionRegistry,
  fileModeBase,
  materializeOps,
  modifiedOwnedContent,
  planProjectedFiles,
  resolveDestination,
} from "../../modes/files.ts";
import { modeScopeGate } from "../../modes/plan.ts";
import { trackedAtOrUnder } from "../../modes/repo.ts";
import { CONFIG_ROLES, configSupport, isConfig, configOps } from "../config.ts";
import { isProjectedRole, requireSupportedCell } from "../../roles/cells.ts";
import {
  assertRoleEnvironment,
  gatePlanSkills,
  hostRoles,
  keptItemsOf,
  ROLE_FILE_PROJECTIONS,
  roleSupport,
  withProjections,
} from "../roles.ts";
import { assertSafeSkillName, planExplode } from "./skill-explode.ts";

const EXPLODE_HOSTS = hostIds();
const FILE_MODES: readonly Mode[] = ["user-explode", "repo-materialize"];

/**
 * Role projections the file modes deliver besides skills. Skills share one
 * store across hosts, so this adapter plans them with the explode engine and
 * applies the same mode rules through `materializeOps`; every other role is a
 * projection whose host cells decide where (and whether) it lands.
 */
export const FILE_PROJECTIONS = createProjectionRegistry();
for (const projection of ROLE_FILE_PROJECTIONS) {
  FILE_PROJECTIONS.register(projection);
}

/**
 * Support for one file-mode cell. Projected roles are available only in
 * cells host evidence marks supported.
 */
function explodeSupport(request: SupportRequest) {
  const reason = routeGate(request, {
    hosts: EXPLODE_HOSTS,
    modes: FILE_MODES,
    roles: ["skill", ...CONFIG_ROLES, ...FILE_PROJECTIONS.roles()],
  });
  const base = supportReport(
    "skill-explode",
    request,
    reason ? { route: "unavailable", reason } : {},
  );
  return configSupport(request, roleSupport("skill-explode", request, base));
}

/**
 * File delivery (`user-explode`, `repo-materialize`) for every registered
 * host: skills into each host's skills directory plus the shared
 * `.agents/skills` store, in symlink or copy mode, and other roles through
 * their registered projections.
 *
 * `plan()` runs the same decision function as the transactional engine
 * (`planExplode`), so collisions, identical-dest skips and store reuse are
 * decided once. Ops mirror the engine's commit: a replaced dest or store is
 * a hash-checked `remove-owned`, copies are `mkdir`/`write-file`/`symlink`
 * with symlink targets kept verbatim, and store mode links the dest to the store.
 * In `repo-materialize` the mode layer then refuses tracked-path changes and
 * records the exclude patterns for what the plan creates.
 */
export const skillExplodeAdapter: DestinationAdapter = {
  id: "skill-explode",
  hosts: EXPLODE_HOSTS,
  modes: FILE_MODES,
  opKinds: ["mkdir", "write-file", "symlink", "remove-owned"],
  hostExec: [],
  recovery: "reversible",
  support: explodeSupport,
  async plan(input: PlanInput): Promise<AdapterPlan> {
    if (isProjectedRole(input.role) && modeScopeGate(input.mode, input.scope) === null) {
      // Unsupported cells fail with their parity state before anything is read.
      requireSupportedCell(hostRoles(input.host), input.role, input.mode, input.scope);
    }
    const support = explodeSupport({ ...input, localSource: true });
    if (support.route === "unavailable") {
      throw new Error(`skill-explode cannot plan ${input.host}: ${support.reason}`);
    }
    const header = {
      adapter: "skill-explode" as const,
      host: input.host,
      mode: input.mode,
      pluginId: input.kept.pluginId,
      recovery: "reversible" as const,
      role: input.role,
      scope: input.scope,
      support,
    };
    if (isConfig(input.role)) {
      assertRoleEnvironment(input);
      if (input.options?.policy?.strict && support.state !== "supported")
        throw new Error("strict projection rejected: " + support.state);
      return { ...header, ...(await configOps(input, fileModeBase(input))) };
    }
    const projection = input.role === "skill" ? undefined : FILE_PROJECTIONS.get(input.role);
    if (projection) {
      const items = keptItemsOf(input, input.role);
      if (items.length > 0) {
        assertRoleEnvironment(input);
      }
      return withProjections(
        { ...header, ...(await planProjectedFiles(projection, input, items)) },
        [],
      );
    }
    // A user-only skill on a host that does not enforce it is rejected here,
    // before any op exists.
    const skillRecords = await gatePlanSkills(input);
    const base = fileModeBase(input);
    const root = join(base, findHost(input.host)!.skillDir);
    const storeRoot = input.options?.storeRoot ?? join(base, ".agents", "skills");
    const repo = input.mode === "repo-materialize" ? (input.options?.repo ?? null) : null;
    // Committed output is shared through git: copies, never links into one
    // machine's checkout.
    const copy = Boolean(input.options?.copy) || repo?.output === "committed";
    if (input.mode === "repo-materialize") {
      // Every directory from the project to the host and store roots must be
      // real: a symlink swapped in on the way would redirect output outside.
      const lstat = (path: string) => input.fs.lstat(path).catch(nullIfAbsent);
      await assertRealDirectories(base, root, "repo-materialize", undefined, lstat);
      if (!copy) {
        await assertRealDirectories(base, storeRoot, "repo-materialize", undefined, lstat);
      }
    }
    const owned = new Set(input.owned);
    const notes: string[] = [];
    const aliases: Record<string, string> = {};
    const sourceSkills: Record<string, string> = {};
    const claimedBy = new Map<string, string>();
    for (const skill of input.kept.skills) {
      assertSafeSkillName(skill.name);
      const { key, name, rule } = resolveDestination(
        input,
        { id: skill.name, name: skill.name, role: "skill" },
        repo?.collisions ?? [],
      );
      const dest = join(root, name);
      if (
        (rule?.action === "keep" || rule?.action === "skip") &&
        !owned.has(name) &&
        (await existsNoFollow(input.fs, dest))
      ) {
        notes.push(`${rule.action} ${dest}: overrides.collisions answer for ${skill.name}`);
        continue;
      }
      const clash = claimedBy.get(name);
      if (clash !== undefined) {
        throw new Error(
          `Skills ${clash} and ${skill.name} both resolve to destination ${name} on ` +
            `${input.host}; give one of them a different overrides.collisions rename`,
        );
      }
      claimedBy.set(name, skill.name);
      sourceSkills[name] = skill.source;
      if (name !== skill.name) {
        aliases[key] = name;
      }
    }
    let decisions: Awaited<ReturnType<typeof planExplode>>;
    try {
      decisions = await planExplode({
        agents: [{ copy, id: input.host, replace: owned, root }],
        copy,
        destRoots: input.options?.destRoots ?? [],
        fs: input.fs,
        retainStoreSkills: new Set(input.options?.retainStoreSkills ?? []),
        skills: Object.keys(sourceSkills),
        sourceSkills,
        storeRoot,
      });
    } catch (error) {
      const collision = /^Explode collision at (.+?): /.exec(
        error instanceof Error ? error.message : "",
      );
      if (collision) {
        throw new CollisionError([collision[1]!]);
      }
      throw error;
    }
    const storeOwners = new Set(input.options?.storeSkills ?? []);
    const ownedPaths = Object.keys(input.options?.ownedHashes ?? {});
    const unownedStore: string[] = [];
    const ops: Op[] = [];
    const writtenStores = new Set<string>();
    // A recursive replacement may restore the gateway's own recorded files
    // (that is what a repair is), but anything the receipt never recorded
    // (notes the user added) is theirs: it stops the plan before any removal.
    const recorded = input.options?.ownedHashes;
    const assertIntact = async (path: string) => {
      if (input.mode !== "repo-materialize" || recorded === undefined) {
        return;
      }
      const extra = (await modifiedOwnedContent(input, path)).filter(
        (file) => recorded[file] === undefined,
      );
      if (extra.length > 0) {
        throw new Error(
          `Refusing to replace ${path}: it holds files the gateway did not install ` +
            `(${extra.join(", ")}); move them, then retry`,
        );
      }
    };
    for (const item of decisions.toWrite) {
      const source = sourceSkills[item.skill]!;
      if (await existsNoFollow(input.fs, item.dest)) {
        await assertIntact(item.dest);
        ops.push({
          kind: "remove-owned",
          path: item.dest,
          expectHash: await ownedPathHash(input.fs, item.dest),
        });
      }
      if (item.copy) {
        ops.push(...(await copyTreeOps(input.fs, source, item.dest)));
        continue;
      }
      if (!writtenStores.has(item.storeDir)) {
        const storeExists = await existsNoFollow(input.fs, item.storeDir);
        let reuse = !item.replace;
        if (
          storeExists &&
          !storeOwners.has(item.skill) &&
          !ownedPaths.some((path) => path.startsWith(`${item.storeDir}${sep}`))
        ) {
          // Nobody here installed this store directory: identical content is
          // linked without being claimed, anything else is local content.
          const identical =
            (await ownedPathHash(input.fs, item.storeDir)) ===
            (await ownedPathHash(input.fs, source));
          const tracked = repo !== null && trackedAtOrUnder(repo, item.storeDir).length > 0;
          if (!identical && !tracked) {
            unownedStore.push(item.storeDir);
          }
          // Tracked, different content is planned as a replacement so the
          // repository guard below reports it as policy-blocked.
          reuse = identical || !tracked;
        }
        if (storeExists && !reuse) {
          await assertIntact(item.storeDir);
          ops.push({
            kind: "remove-owned",
            path: item.storeDir,
            expectHash: await ownedPathHash(input.fs, item.storeDir),
          });
        }
        if (!storeExists || !reuse) {
          ops.push(...(await copyTreeOps(input.fs, source, item.storeDir)));
        }
        writtenStores.add(item.storeDir);
      }
      ops.push({ kind: "mkdir", path: dirname(item.dest) });
      ops.push({ kind: "symlink", path: item.dest, target: item.storeDir });
    }
    if (unownedStore.length > 0) {
      throw new CollisionError(unownedStore);
    }
    const roots = copy ? [root] : [root, storeRoot];
    const materialize = await materializeOps(input, ops, roots);
    return withProjections(
      {
        ...header,
        aliases,
        roots,
        ops,
        notes: [
          ...notes,
          ...decisions.skipped.map(
            (item) =>
              `skipped identical ${item.dest} (not claiming ${item.skill} on ${item.agent})`,
          ),
        ],
        owns: { files: { ...decisions.claimed[input.host] }, root },
        ...(materialize ? { materialize } : {}),
        ...(input.mode === "repo-materialize" ? { base } : {}),
      },
      skillRecords,
    );
  },
  verify(plan, env) {
    return verifyPlanOps(plan, env.fs);
  },
};
