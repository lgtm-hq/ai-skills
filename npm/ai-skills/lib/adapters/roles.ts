/**
 * Role delivery shared by the adapters: each host's role cells, the file-mode
 * projections registered with the mode layer, the native envelope entries,
 * and the skill invocation gate.
 *
 * Host knowledge stays in `lib/adapters/<host>/roles.ts`; this module only
 * looks tables up by host ID.
 */
import { configSupport, configOps, CONFIG_ROLES, destination, isConfig } from "./config.ts";
import { dirname, join } from "node:path";

import { CLAUDE_CODE_ROLES } from "./claude-code/roles.ts";
import { CODEX_ROLES } from "./codex/roles.ts";
import { CURSOR_ROLES } from "./cursor/roles.ts";
import { existsNoFollow, ownedPathHash, sha256 } from "./fs.ts";
import { assertInsideRoot, assertSafeSkillName } from "./shared/skill-explode.ts";
import type {
  AdapterPlan,
  HostId,
  KeptItem,
  Mode,
  Op,
  PlanInput,
  ProjectionRecord,
  Scope,
  SupportReport,
  SupportRequest,
} from "./types.ts";
import { CollisionError, distinctFiles, foldedVariants } from "../modes/files.ts";
import type { RoleProjection } from "../modes/files.ts";
import { markerConfigKey } from "../modes/marker-block.ts";
import { aliasKey } from "../modes/plan.ts";
import type { HostRoles, ProjectedRole } from "../roles/cells.ts";
import {
  isProjectedRole,
  PROJECTED_ROLES,
  renderCapability,
  requireSupportedCell,
  roleCell,
  supportedAlternatives,
} from "../roles/cells.ts";
import { lostFieldNames, UnsupportedCellError } from "../roles/semantics.ts";
import { nativeScopeGate } from "./support.ts";
import { gateSkills } from "../roles/skill.ts";

const TABLES: ReadonlyMap<HostId, HostRoles> = new Map(
  [CLAUDE_CODE_ROLES, CODEX_ROLES, CURSOR_ROLES].map((table) => [table.host, table]),
);

/**
 * Refuse a native request at a scope the host route cannot serve (#584),
 * before any fs read, op or exec. The error carries the cell's state, names
 * the host, the scope and the mode to use instead, and lists the role's
 * supported cells on the same host.
 *
 * @throws {UnsupportedCellError} When the scope is unsupported.
 */
export function refuseUnsupportedScope(
  input: Pick<PlanInput, "host" | "mode" | "role" | "scope"> & {
    kept?: Pick<PlanInput["kept"], "items">;
  },
): void {
  const refused = nativeScopeGate({ ...input, localSource: true });
  if (!refused) {
    return;
  }
  // The plan's role and every kept role it would deliver.
  const roles = new Set(
    [input.role, ...(input.kept?.items ?? []).map((item) => item.role)].filter(isProjectedRole),
  );
  throw new UnsupportedCellError(
    input,
    refused.state,
    refused.reason ?? "unsupported scope",
    [...roles].flatMap((role) => supportedAlternatives(hostRoles(input.host), role, input)),
  );
}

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
  if (isConfig(request.role)) return configSupport(request, base);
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
export const ENVELOPE_ROLE_DIRS = [
  "agents",
  "commands",
  "rules",
  "payloads",
  "hooks",
  "mcp.json",
  ".mcp.json",
] as const;

/**
 * Refuse a cell whose host configuration moves it off the measured location.
 *
 * @throws {Error} From the host table's `assertEnvironment`.
 */
export function assertRoleEnvironment(
  input: Pick<PlanInput, "env" | "host" | "mode" | "scope">,
): void {
  hostRoles(input.host).assertEnvironment?.(
    { mode: input.mode, scope: input.scope },
    { home: input.env.home, ...(input.env.vars ? { vars: input.env.vars } : {}) },
  );
}

/**
 * The hash this package's receipt records for `path`, or undefined when the
 * receipt does not give `path` to this package.
 */
export function ownRecordedHash(
  input: Pick<PlanInput, "kept" | "options">,
  path: string,
): string | undefined {
  const hash = input.options?.ownedHashes?.[path];
  return hash !== undefined && input.options?.ownerOf?.[path] === input.kept.pluginId
    ? hash
    : undefined;
}

/** Case- and normalization-insensitive form of a destination path. */
export function foldPath(path: string): string {
  return path.normalize("NFC").toLowerCase();
}

/**
 * Ops that place a native plugin's role entries under `pluginDir`, with
 * their projection records.
 *
 * Every role present in the kept set must have a supported native cell on
 * the host; anything else rejects the plan before an op exists. An existing
 * entry is replaced only when this package's receipt owns it and it still
 * has the installed hash; identical unowned content is left unclaimed (its
 * record is kept), and anything else is refused.
 *
 * @throws {UnsupportedCellError} For a kept role with no supported cell.
 * @throws {ProjectionRejectedError} For an unaccepted widening loss.
 * @throws {CollisionError} For an entry that exists and is not this package's.
 */
export async function envelopeRoleOps(
  input: PlanInput,
  pluginDir: string,
  options: { effectiveScope?: Scope } = {},
): Promise<{
  ops: Op[];
  records: ProjectionRecord[];
  aliases: Record<string, string>;
  notes: string[];
  written: Set<string>;
  configs: NonNullable<AdapterPlan["configs"]>;
}> {
  const roles = hostRoles(input.host);
  const ops: Op[] = [];
  const records: ProjectionRecord[] = [];
  const aliases: Record<string, string> = {};
  const notes: string[] = [];
  const written = new Set<string>();
  const claimed = new Map<string, string>();
  const unowned: string[] = [];
  const items = [...(input.kept.items ?? [])].sort((left, right) =>
    left.id < right.id ? -1 : left.id > right.id ? 1 : 0,
  );
  if (items.length > 0) {
    assertRoleEnvironment(input);
  }
  const configs: NonNullable<AdapterPlan["configs"]> = [];
  if (input.kept.items !== undefined) {
    for (const role of CONFIG_ROLES) {
      if (!items.some((item) => item.role === role)) {
        // staleRoleEntryOps retires the native files for an empty inventory.
        // Release their per-key receipts in the same journal transaction.
        const target = destination({ ...input, role });
        if (target) {
          const file = join(pluginDir, target);
          if (
            input.options?.claims?.some((c) => c.package === input.kept.pluginId && c.file === file)
          )
            configs.push({ file, claims: [] });
        }
        continue;
      }
      // Executable plugin routes still lack strict parity qualification.
      if (input.options?.policy?.strict) throw new Error("strict projection rejected");
      const request = { ...input, role };
      const registration = await configOps(request, pluginDir);
      configs.push(...registration.configs);
      ops.push(...registration.ops);
      notes.push(...registration.notes);
      for (const op of registration.ops) if (op.kind !== "host-exec") written.add(op.path);
    }
  }
  for (const item of items) {
    if (isConfig(item.role)) continue;
    if (!isProjectedRole(item.role)) {
      throw new Error(`${item.id}: role ${item.role} has no native projection`);
    }
    const target = requireSupportedCell(roles, item.role, input.mode, input.scope);
    if (target.kind !== "directory") {
      throw new Error(`${item.id}: a native envelope has no shared file for ${item.role}`);
    }
    assertSafeSkillName(item.name);
    // A symlinked source could pull content from anywhere; the file modes
    // refuse it the same way.
    const info = await input.fs.lstat(item.source);
    if (!info.isFile()) {
      throw new Error(
        `${item.id}: a converted entry needs one regular source file (${item.source})`,
      );
    }
    const rendered = renderCapability(item, await input.fs.readFile(item.source), {
      acceptances: input.options?.projection ?? [],
      mode: input.mode,
      owner: input.kept.pluginId,
      roles,
      scope: input.scope,
      ...(options.effectiveScope === undefined ? {} : { effectiveScope: options.effectiveScope }),
      ...(input.kept.publisher === undefined ? {} : { publisher: input.kept.publisher }),
    });
    const dir = join(pluginDir, target.dir);
    const dest = join(dir, `${item.name}${rendered.suffix}`);
    assertInsideRoot(dir, dest);
    const clash = claimed.get(foldPath(dest));
    if (clash !== undefined) {
      throw new Error(`Capabilities ${clash} and ${item.id} both resolve to ${dest}`);
    }
    claimed.set(foldPath(dest), item.id);
    records.push(rendered.record);
    aliases[aliasKey(input.kept.pluginId, input.host, item.role, item.id)] = item.name;
    const hash = sha256(rendered.content);
    // This package's entry under another spelling (`Guide.mdc` for
    // `guide.mdc`): the very same file on a case-insensitive volume is
    // replaced in place, so cleanup never sees it as stale; a distinct one
    // (a case-sensitive volume) retires through the stale cleanup.
    let replaced = false;
    for (const variant of await foldedVariants(input.fs, dir, `${item.name}${rendered.suffix}`)) {
      const installed = ownRecordedHash(input, variant);
      if (installed === undefined) {
        unowned.push(variant);
        continue;
      }
      if (!(await distinctFiles(input.fs, variant, dest))) {
        if ((await ownedPathHash(input.fs, variant)) !== installed) {
          throw new Error(`Refusing to replace ${variant}: it changed since it was installed`);
        }
        ops.push({ expectHash: installed, kind: "remove-owned", path: variant });
        written.add(variant);
        replaced = true;
      }
    }
    if (!replaced && (await existsNoFollow(input.fs, dest))) {
      const current = await ownedPathHash(input.fs, dest);
      const recorded = ownRecordedHash(input, dest);
      if (recorded === undefined) {
        if (current === hash) {
          notes.push(`skipped identical ${dest} (not claiming ${item.id} on ${input.host})`);
          continue;
        }
        unowned.push(dest);
        continue;
      }
      if (current !== recorded) {
        throw new Error(`Refusing to replace ${dest}: it changed since it was installed`);
      }
    }
    written.add(dest);
    ops.push(
      { kind: "mkdir", path: dir },
      { content: rendered.content, hash, kind: "write-file", mode: 0o644, path: dest },
    );
  }
  if (unowned.length > 0) {
    throw new CollisionError(unowned);
  }
  return { aliases, notes, ops, records, written, configs };
}

/**
 * Removals for entries this package installed under the envelope's role
 * directories that its complete inventory no longer writes.
 *
 * Only an entry the receipt records as this package's, still holding the
 * hash it installed, is removed; an edited one is kept and reported, and
 * anything the receipt does not give this package (a personal file) is
 * never touched. Without an inventory (`kept.items` omitted) nothing retires.
 */
export async function staleRoleEntryOps(
  input: PlanInput,
  pluginDir: string,
  existing: ReadonlyArray<{ relative: string; kind: string }>,
  written: ReadonlySet<string>,
): Promise<{ ops: Op[]; notes: string[] }> {
  const ops: Op[] = [];
  const notes: string[] = [];
  if (input.kept.items === undefined) {
    return { notes, ops };
  }
  for (const entry of existing) {
    const top = entry.relative.split("/")[0]!;
    if (entry.kind === "dir" || !(ENVELOPE_ROLE_DIRS as readonly string[]).includes(top)) {
      continue;
    }
    const path = join(pluginDir, entry.relative);
    if (written.has(path)) {
      continue;
    }
    const recorded = ownRecordedHash(input, path);
    if (recorded === undefined) {
      continue;
    }
    if ((await ownedPathHash(input.fs, path)) !== recorded) {
      notes.push(`kept ${path}: it changed since it was installed`);
      continue;
    }
    ops.push({ expectHash: recorded, kind: "remove-owned", path });
  }
  return { notes, ops };
}

/**
 * Judge the kept skills' invocation restrictions for this plan's host.
 *
 * @throws {ProjectionRejectedError} For an unaccepted widening loss.
 */
export function gatePlanSkills(
  input: PlanInput,
  options: { effectiveScope?: Scope } = {},
): Promise<ProjectionRecord[]> {
  return gateSkills(input.fs, input.kept.skills, {
    acceptances: input.options?.projection ?? [],
    mode: input.mode,
    owner: input.kept.pluginId,
    roles: hostRoles(input.host),
    scope: input.scope,
    ...(options.effectiveScope === undefined ? {} : { effectiveScope: options.effectiveScope }),
    ...(input.kept.publisher === undefined ? {} : { publisher: input.kept.publisher }),
  });
}

/**
 * Projected roles one package has recorded entries for on a host in a file
 * mode: receipt paths it owns in that role's directory, or a marker block it
 * owns in that role's shared file. A later plan with a complete inventory
 * retires them when they are no longer kept.
 */
export function recordedFileRoles(
  host: HostId,
  mode: Mode,
  base: string,
  owner: string,
  receipt: {
    paths?: Record<string, { owner: string }>;
    configKeys?: Record<string, { owner: string }>;
  } | null,
): ProjectedRole[] {
  const scope = fileModeScope(mode);
  const found: ProjectedRole[] = [];
  for (const role of PROJECTED_ROLES) {
    const cell = roleCell(hostRoles(host), role, mode, scope);
    if (cell.state !== "supported" || !cell.target) {
      continue;
    }
    if (cell.target.kind === "directory") {
      const dir = join(base, cell.target.dir);
      if (
        Object.entries(receipt?.paths ?? {}).some(
          ([path, owned]) => owned.owner === owner && dirname(path) === dir,
        )
      ) {
        found.push(role);
      }
      continue;
    }
    const key = markerConfigKey(join(base, cell.target.file), owner);
    if (receipt?.configKeys?.[key]?.owner === owner) {
      found.push(role);
    }
  }
  return found;
}

/**
 * Directories role entries may be written to for one scope: every host's
 * supported file-mode directories under `base`, and the envelope role
 * directories of each native plugin tree in `treeRoots`.
 */
export function roleEntryDirs(
  scope: Scope,
  base: string,
  treeRoots: readonly string[],
  host?: HostId,
): string[] {
  const mode: Mode = scope === "project" ? "repo-materialize" : "user-explode";
  const dirs = new Set<string>();
  for (const table of TABLES.values()) {
    if (host !== undefined && table.host !== host) {
      continue;
    }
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

/**
 * Shared files (marker-block targets) a host's supported cells write in one
 * file mode, under `base`.
 */
export function roleSharedFiles(host: HostId, mode: Mode, base: string): string[] {
  const files = new Set<string>();
  for (const role of PROJECTED_ROLES) {
    const cell = roleCell(hostRoles(host), role, mode, fileModeScope(mode));
    if (cell.state === "supported" && cell.target?.kind === "marker-block") {
      files.add(join(base, cell.target.file));
    }
  }
  return [...files].sort();
}

/**
 * Directories each projected role's entries occupy inside a host's native
 * plugin tree at `pluginDir` (supported native cells only).
 */
export function nativeRoleEntryRoles(
  host: HostId,
  scope: Scope,
  pluginDir: string,
): Array<{ role: ProjectedRole; dir: string }> {
  return PROJECTED_ROLES.flatMap((role) => {
    const cell = roleCell(hostRoles(host), role, "native-plugin", scope);
    return cell.state === "supported" && cell.target?.kind === "directory"
      ? [{ dir: join(pluginDir, cell.target.dir), role }]
      : [];
  });
}

/** Items of one role in the kept set. */
export function keptItemsOf(input: PlanInput, role: string): KeptItem[] {
  return (input.kept.items ?? []).filter((item) => item.role === role);
}
