/**
 * Role delivery shared by the adapters: each host's role cells, the file-mode
 * projections registered with the mode layer, the native envelope entries,
 * and the skill invocation gate.
 *
 * Host knowledge stays in `lib/adapters/<host>/roles.ts`; this module only
 * looks tables up by host ID.
 */
import { join } from "node:path";

import { CLAUDE_CODE_ROLES } from "./claude-code/roles.ts";
import { CODEX_ROLES } from "./codex/roles.ts";
import { CURSOR_ROLES } from "./cursor/roles.ts";
import { ownedPathHash, sha256 } from "./fs.ts";
import { assertInsideRoot, assertSafeSkillName } from "./shared/skill-explode.ts";
import type {
  AdapterPlan,
  HostId,
  KeptItem,
  Mode,
  Op,
  PlanInput,
  ProjectionRecord,
  ReadOnlyFs,
  Scope,
  SupportReport,
  SupportRequest,
} from "./types.ts";
import type { RoleProjection } from "../modes/files.ts";
import { aliasKey } from "../modes/plan.ts";
import type { HostRoles, ProjectedRole } from "../roles/cells.ts";
import {
  isProjectedRole,
  PROJECTED_ROLES,
  renderCapability,
  requireSupportedCell,
  roleCell,
} from "../roles/cells.ts";
import { lostFieldNames } from "../roles/semantics.ts";
import { gateSkills } from "../roles/skill.ts";

const TABLES: ReadonlyMap<HostId, HostRoles> = new Map(
  [CLAUDE_CODE_ROLES, CODEX_ROLES, CURSOR_ROLES].map((table) => [table.host, table]),
);

/**
 * A host's role cells. A host without a table has no role projection, and
 * no host-only skill field is recorded as enforced there.
 */
export function hostRoles(host: HostId): HostRoles {
  return (
    TABLES.get(host) ?? {
      cells: {},
      fallback: {
        reason: `no role projection is registered for ${host}`,
        state: "adapter-missing",
      },
      host,
      skillInvocation: "unverified",
    }
  );
}

/**
 * Support for a projected-role cell: available only when evidence marks it
 * supported; otherwise unavailable with the recorded state.
 */
export function roleSupport(
  adapter: SupportReport["adapter"],
  request: SupportRequest,
  base: SupportReport,
): SupportReport {
  if (!isProjectedRole(request.role) || base.route === "unavailable") {
    return base;
  }
  const cell = roleCell(hostRoles(request.host), request.role, request.mode, request.scope);
  return cell.state === "supported"
    ? { ...base, adapter, reason: cell.reason, state: "supported" }
    : { ...base, adapter, reason: cell.reason, route: "unavailable", state: cell.state };
}

/**
 * Name the lost fields on a plan's support report when any projection lost
 * one. A `supported` plan becomes `partial`; a weaker state is kept, since a
 * loss never upgrades a parity claim.
 */
export function withProjections(
  plan: AdapterPlan,
  records: readonly ProjectionRecord[],
): AdapterPlan {
  const all = [...(plan.projections ?? []), ...records];
  if (all.length === 0) {
    return plan;
  }
  const lost = lostFieldNames(all);
  return {
    ...plan,
    projections: all,
    support:
      lost.length === 0
        ? plan.support
        : {
            ...plan.support,
            lostFields: [...new Set([...plan.support.lostFields, ...lost])].sort(),
            state: plan.support.state === "supported" ? "partial" : plan.support.state,
          },
  };
}

/** The scope a file mode delivers to. */
function fileModeScope(mode: Mode): Scope {
  return mode === "repo-materialize" ? "project" : "user";
}

/**
 * The mode layer's projection for one role: destinations and conversions
 * come from the host's supported cells.
 */
function fileProjection(role: ProjectedRole): RoleProjection {
  const target = (host: HostId, mode: Mode) => {
    const cell = roleCell(hostRoles(host), role, mode, fileModeScope(mode));
    return cell.state === "supported" ? (cell.target ?? null) : null;
  };
  return {
    destination(host, mode) {
      const found = target(host, mode);
      return found?.kind === "directory" ? found.dir : null;
    },
    render(item, source, input) {
      return renderCapability(item, source, {
        acceptances: input.options?.projection ?? [],
        mode: input.mode,
        owner: input.kept.pluginId,
        roles: hostRoles(input.host),
        scope: input.scope,
        ...(input.kept.publisher === undefined ? {} : { publisher: input.kept.publisher }),
      });
    },
    role,
    sharedFile(host, mode) {
      const found = target(host, mode);
      return found?.kind === "marker-block" ? found.file : null;
    },
  };
}

/** File-mode projections for every projected role. */
export const ROLE_FILE_PROJECTIONS: readonly RoleProjection[] = PROJECTED_ROLES.map(fileProjection);

/** Plugin-root directories role entries may occupy inside a native envelope. */
export const ENVELOPE_ROLE_DIRS = ["agents", "commands", "rules"] as const;

/**
 * Ops that place a native plugin's role entries under `pluginDir`, with
 * their projection records.
 *
 * Every role present in the kept set must have a supported native cell on
 * the host; anything else rejects the plan before an op exists.
 *
 * @throws {UnsupportedCellError} For a kept role with no supported cell.
 * @throws {ProjectionRejectedError} For an unaccepted widening loss.
 */
export async function envelopeRoleOps(
  input: PlanInput,
  pluginDir: string,
): Promise<{ ops: Op[]; records: ProjectionRecord[]; aliases: Record<string, string> }> {
  const roles = hostRoles(input.host);
  const ops: Op[] = [];
  const records: ProjectionRecord[] = [];
  const aliases: Record<string, string> = {};
  const claimed = new Map<string, string>();
  const items = [...(input.kept.items ?? [])].sort((left, right) =>
    left.id < right.id ? -1 : left.id > right.id ? 1 : 0,
  );
  for (const item of items) {
    if (!isProjectedRole(item.role)) {
      throw new Error(`${item.id}: role ${item.role} has no native projection`);
    }
    const target = requireSupportedCell(roles, item.role, input.mode, input.scope);
    if (target.kind !== "directory") {
      throw new Error(`${item.id}: a native envelope has no shared file for ${item.role}`);
    }
    assertSafeSkillName(item.name);
    const rendered = renderCapability(item, await input.fs.readFile(item.source), {
      acceptances: input.options?.projection ?? [],
      mode: input.mode,
      owner: input.kept.pluginId,
      roles,
      scope: input.scope,
      ...(input.kept.publisher === undefined ? {} : { publisher: input.kept.publisher }),
    });
    const dir = join(pluginDir, target.dir);
    const dest = join(dir, `${item.name}${rendered.suffix}`);
    assertInsideRoot(dir, dest);
    const clash = claimed.get(dest);
    if (clash !== undefined) {
      throw new Error(`Capabilities ${clash} and ${item.id} both resolve to ${dest}`);
    }
    claimed.set(dest, item.id);
    ops.push(
      { kind: "mkdir", path: dir },
      {
        content: rendered.content,
        hash: sha256(rendered.content),
        kind: "write-file",
        mode: 0o644,
        path: dest,
      },
    );
    records.push(rendered.record);
    aliases[aliasKey(input.kept.pluginId, input.host, item.role, item.id)] = item.name;
  }
  return { aliases, ops, records };
}

/**
 * Removals for files a previous render left under the envelope's role
 * directories that this render no longer writes (hash-checked).
 */
export async function staleRoleEntryOps(
  fs: ReadOnlyFs,
  pluginDir: string,
  existing: ReadonlyArray<{ relative: string; kind: string }>,
  written: ReadonlySet<string>,
): Promise<Op[]> {
  const removals: Op[] = [];
  for (const entry of existing) {
    const top = entry.relative.split("/")[0]!;
    if (entry.kind === "dir" || !(ENVELOPE_ROLE_DIRS as readonly string[]).includes(top)) {
      continue;
    }
    const path = join(pluginDir, entry.relative);
    if (entry.kind === "file" && written.has(path)) {
      continue;
    }
    removals.push({ expectHash: await ownedPathHash(fs, path), kind: "remove-owned", path });
  }
  return removals;
}

/**
 * Judge the kept skills' invocation restrictions for this plan's host.
 *
 * @throws {ProjectionRejectedError} For an unaccepted widening loss.
 */
export function gatePlanSkills(input: PlanInput): Promise<ProjectionRecord[]> {
  return gateSkills(input.fs, input.kept.skills, {
    acceptances: input.options?.projection ?? [],
    mode: input.mode,
    owner: input.kept.pluginId,
    roles: hostRoles(input.host),
    scope: input.scope,
    ...(input.kept.publisher === undefined ? {} : { publisher: input.kept.publisher }),
  });
}

/**
 * Directories role entries may be written to for one scope: every host's
 * supported file-mode directories under `base`, and the envelope role
 * directories of each native plugin tree in `treeRoots`.
 */
export function roleEntryDirs(scope: Scope, base: string, treeRoots: readonly string[]): string[] {
  const mode: Mode = scope === "project" ? "repo-materialize" : "user-explode";
  const dirs = new Set<string>();
  for (const table of TABLES.values()) {
    for (const role of PROJECTED_ROLES) {
      const cell = roleCell(table, role, mode, scope);
      if (cell.state === "supported" && cell.target?.kind === "directory") {
        dirs.add(join(base, cell.target.dir));
      }
    }
  }
  for (const root of treeRoots) {
    for (const dir of ENVELOPE_ROLE_DIRS) {
      dirs.add(join(root, dir));
    }
  }
  return [...dirs].sort();
}

/** Items of one role in the kept set. */
export function keptItemsOf(input: PlanInput, role: string): KeptItem[] {
  return (input.kept.items ?? []).filter((item) => item.role === role);
}
