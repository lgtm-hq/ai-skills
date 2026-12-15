import { dirname, join } from "node:path";

import { verifyPlanOps } from "../execute.ts";
import { copyTreeOps, existsNoFollow, ownedPathHash } from "../fs.ts";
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
  createProjectionRegistry,
  fileModeBase,
  materializeOps,
  planProjectedFiles,
} from "../../modes/files.ts";
import { planExplode } from "./skill-explode.ts";

const EXPLODE_HOSTS = hostIds();
const FILE_MODES: readonly Mode[] = ["user-explode", "repo-materialize"];

/**
 * Role projections the file modes deliver besides skills. Skills share one
 * store across hosts, so this adapter plans them with the explode engine and
 * applies the same mode rules through `materializeOps`; every other role is a
 * plain projection (#583 registers instruction, specialist and workflow).
 */
export const FILE_PROJECTIONS = createProjectionRegistry();

/**
 * Support for one file-mode cell.
 */
function explodeSupport(request: SupportRequest) {
  const reason = routeGate(request, {
    hosts: EXPLODE_HOSTS,
    modes: FILE_MODES,
    roles: ["skill", ...FILE_PROJECTIONS.roles()],
  });
  return supportReport("skill-explode", request, reason ? { route: "unavailable", reason } : {});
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
    const projection = input.role === "skill" ? undefined : FILE_PROJECTIONS.get(input.role);
    if (projection) {
      const items = (input.kept.items ?? []).filter((item) => item.role === input.role);
      return { ...header, ...(await planProjectedFiles(projection, input, items)) };
    }
    const base = fileModeBase(input);
    const root = join(base, findHost(input.host)!.skillDir);
    const storeRoot = input.options?.storeRoot ?? join(base, ".agents", "skills");
    const copy = Boolean(input.options?.copy);
    const sourceSkills = Object.fromEntries(
      input.kept.skills.map((skill) => [skill.name, skill.source]),
    );
    const decisions = await planExplode({
      agents: [{ copy, id: input.host, replace: new Set(input.owned), root }],
      copy,
      destRoots: input.options?.destRoots ?? [],
      fs: input.fs,
      retainStoreSkills: new Set(input.options?.retainStoreSkills ?? []),
      skills: input.kept.skills.map((skill) => skill.name),
      sourceSkills,
      storeRoot,
    });
    const ops: Op[] = [];
    const writtenStores = new Set<string>();
    for (const item of decisions.toWrite) {
      const source = sourceSkills[item.skill]!;
      if (await existsNoFollow(input.fs, item.dest)) {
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
        if (storeExists && item.replace) {
          ops.push({
            kind: "remove-owned",
            path: item.storeDir,
            expectHash: await ownedPathHash(input.fs, item.storeDir),
          });
        }
        if (!storeExists || item.replace) {
          ops.push(...(await copyTreeOps(input.fs, source, item.storeDir)));
        }
        writtenStores.add(item.storeDir);
      }
      ops.push({ kind: "mkdir", path: dirname(item.dest) });
      ops.push({ kind: "symlink", path: item.dest, target: item.storeDir });
    }
    const roots = copy ? [root] : [root, storeRoot];
    const materialize = await materializeOps(input, ops, roots);
    return {
      ...header,
      roots,
      ops,
      notes: decisions.skipped.map(
        (item) => `skipped identical ${item.dest} (not claiming ${item.skill} on ${item.agent})`,
      ),
      owns: { files: { ...decisions.claimed[input.host] }, root },
      ...(materialize ? { materialize } : {}),
    };
  },
  verify(plan, env) {
    return verifyPlanOps(plan, env.fs);
  },
};
