/**
 * The file modes (`user-explode`, `repo-materialize`) over per-role projections.
 *
 * An adapter registers one projection per role it can deliver as files: where
 * that role's entries live on a host, or which shared single file receives it
 * as a marker block. This module turns kept items into ops through any such
 * projection, so a new role needs a projection and no change here.
 */
import { join, relative, resolve, sep } from "node:path";

import { copyTreeOps, existsNoFollow, ownedPathHash, sha256 } from "../adapters/fs.ts";
import type {
  AdapterPlan,
  CollisionRule,
  HostId,
  KeptItem,
  MarkerBlockEdit,
  Mode,
  Op,
  PlanInput,
  ReadOnlyFs,
  RepoContext,
} from "../adapters/types.ts";
import { aliasKey, modeScopeGate } from "./plan.ts";
import { excludeEntries, guardTrackedPaths, PolicyBlockedError, trackedAtOrUnder } from "./repo.ts";

/** Kebab-case destination names; nothing that could leave the role's directory. */
const DEST_NAME = /^[a-z0-9]+(?:[-_.][a-z0-9]+)*$/i;

/** Where one role's kept items land as files. */
export interface RoleProjection {
  /** Role key; opaque to the mode layer. */
  readonly role: string;
  /**
   * Directory (relative to the scope base) holding one entry per kept item,
   * or null when no route is recorded for this host and mode.
   */
  destination(host: HostId, mode: Mode): string | null;
  /**
   * Shared single file (relative to the scope base) that receives the role's
   * content as a managed marker block instead, or null. Requires opt-in.
   */
  sharedFile?(host: HostId, mode: Mode): string | null;
}

/** A set of role projections, created per adapter or per test. */
export interface ProjectionRegistry {
  register(projection: RoleProjection): RoleProjection;
  get(role: string): RoleProjection | undefined;
  roles(): string[];
}

/**
 * Create an empty projection registry.
 *
 * @throws {Error} From `register` when a role is registered twice.
 */
export function createProjectionRegistry(): ProjectionRegistry {
  const projections = new Map<string, RoleProjection>();
  return {
    register(projection) {
      if (projections.has(projection.role)) {
        throw new Error(`A projection for role ${projection.role} is already registered`);
      }
      projections.set(projection.role, Object.freeze(projection));
      return projection;
    },
    get(role) {
      return projections.get(role);
    },
    roles() {
      return [...projections.keys()];
    },
  };
}

/** A destination name already holds content the gateway does not own. */
export class CollisionError extends Error {
  readonly paths: string[];

  constructor(paths: string[]) {
    super(
      `Destination collision with local or unowned content: ${paths.join(", ")}. ` +
        "Nothing was written. Resolve it with an overrides.collisions entry " +
        "(keep, rename or skip) in the repository's ai-skills.yaml, or move the content.",
    );
    this.name = "CollisionError";
    this.paths = paths;
  }
}

/** What the file-mode planner returns, shaped like the plan fields it fills. */
export type FilePlanParts = Pick<
  AdapterPlan,
  "aliases" | "materialize" | "notes" | "ops" | "owns" | "roots"
>;

/**
 * Directory a file-mode scope's paths hang from.
 */
export function fileModeBase(input: Pick<PlanInput, "env" | "mode">): string {
  return input.mode === "repo-materialize" ? input.env.cwd : input.env.home;
}

/**
 * Plan one role's kept items through its projection.
 *
 * Collisions are decided before any op exists: an absent destination is
 * created, an owned one is replaced (hash-checked), identical unowned content
 * is skipped without claiming it, and anything else is rejected unless an
 * `overrides.collisions` answer keeps, skips or renames it. A capability with
 * a recorded alias keeps that destination, even after it is renamed.
 *
 * @throws {Error} When the mode and scope disagree or no route is recorded.
 * @throws {CollisionError} For unresolved collisions.
 * @throws {PolicyBlockedError} When repo output would change a protected tracked path.
 */
export async function planProjectedFiles(
  projection: RoleProjection,
  input: PlanInput,
  items: readonly KeptItem[],
): Promise<FilePlanParts> {
  const gate = modeScopeGate(input.mode, input.scope);
  if (gate) {
    throw new Error(gate);
  }
  const base = fileModeBase(input);
  const owner = input.kept.pluginId;
  const shared = projection.sharedFile?.(input.host, input.mode) ?? null;
  if (shared !== null) {
    return planSharedFile(input, items, join(base, shared));
  }
  const directory = projection.destination(input.host, input.mode);
  if (directory === null) {
    throw new Error(
      `no ${projection.role} route is recorded for ${input.host} in ${input.mode}; ` +
        "it stays unsupported until host evidence records one",
    );
  }
  const root = join(base, directory);
  const repo = input.mode === "repo-materialize" ? (input.options?.repo ?? null) : null;
  const collisions = repo?.collisions ?? [];
  const aliases: Record<string, string> = {};
  const ops: Op[] = [];
  const notes: string[] = [];
  const files: Record<string, string> = {};
  const unresolved: string[] = [];
  const blocked: string[] = [];
  const owned = new Set(input.owned);
  for (const item of items) {
    const key = aliasKey(owner, input.host, item.role, item.id);
    const rule = collisions.find((candidate) => candidate.capability === item.id);
    const name = input.options?.aliases?.[key] ?? renamed(rule) ?? item.name;
    assertDestName(name);
    const dest = join(root, name);
    const sourceTree = (await input.fs.lstat(item.source)).isDirectory();
    if (await existsNoFollow(input.fs, dest)) {
      if (!owned.has(name)) {
        if (
          (await ownedPathHash(input.fs, dest)) === (await ownedPathHash(input.fs, item.source))
        ) {
          notes.push(`skipped identical ${dest} (not claiming ${item.id} on ${input.host})`);
          continue;
        }
        if (rule?.action === "keep" || rule?.action === "skip") {
          notes.push(`${rule.action} ${dest}: overrides.collisions answer for ${item.id}`);
          continue;
        }
        // A tracked destination is the repository's, not a collision to answer.
        const tracked = repo ? trackedAtOrUnder(repo, dest) : [];
        if (tracked.length > 0) {
          blocked.push(...tracked);
          continue;
        }
        unresolved.push(dest);
        continue;
      }
      ops.push({
        expectHash: await ownedPathHash(input.fs, dest),
        kind: "remove-owned",
        path: dest,
      });
    }
    const itemOps = sourceTree
      ? await copyTreeOps(input.fs, item.source, dest)
      : await fileOps(input.fs, item.source, dest);
    for (const op of itemOps) {
      if (op.kind === "write-file") {
        files[relative(root, op.path).split(sep).join("/")] = op.hash;
      } else if (op.kind === "symlink") {
        files[relative(root, op.path).split(sep).join("/")] = sha256(`symlink:${op.target}`);
      }
    }
    ops.push(...itemOps);
    aliases[key] = name;
  }
  if (blocked.length > 0 && repo) {
    throw new PolicyBlockedError(
      `${input.mode} would replace tracked files it does not own`,
      [...new Set(blocked)].sort(),
    );
  }
  if (unresolved.length > 0) {
    throw new CollisionError(unresolved);
  }
  if (repo) {
    await guardTrackedPaths(ops, repo, new Set(input.options?.ownedPaths ?? []), input.fs);
  }
  return {
    aliases,
    materialize: repoEdits(input, repo, ops, [root], []),
    notes,
    ops,
    owns: { files, root },
    roots: [root],
  };
}

/**
 * Apply the repo-materialize rules to ops another planner produced (for
 * example a role whose delivery shares a store across hosts).
 *
 * @throws {PolicyBlockedError} When an op would change a protected tracked path.
 */
export async function materializeOps(
  input: PlanInput,
  ops: readonly Op[],
  roots: readonly string[],
): Promise<AdapterPlan["materialize"]> {
  if (input.mode !== "repo-materialize") {
    return undefined;
  }
  const repo = input.options?.repo ?? null;
  if (repo) {
    await guardTrackedPaths(ops, repo, new Set(input.options?.ownedPaths ?? []), input.fs);
  }
  return repoEdits(input, repo, ops, roots, []);
}

async function planSharedFile(
  input: PlanInput,
  items: readonly KeptItem[],
  path: string,
): Promise<FilePlanParts> {
  if (!input.options?.allowMarkerBlock) {
    throw new Error(
      `${path} is a shared file; a managed marker block is written only with ` +
        "--allow-marker-block (or a persisted override)",
    );
  }
  const parts: string[] = [];
  for (const item of [...items].sort((left, right) => (left.id < right.id ? -1 : 1))) {
    parts.push(new TextDecoder().decode(await input.fs.readFile(item.source)));
  }
  const body = parts.map((part) => (part.endsWith("\n") ? part : `${part}\n`)).join("\n");
  const repo = input.mode === "repo-materialize" ? (input.options?.repo ?? null) : null;
  const blocks: MarkerBlockEdit[] = [{ body, key: input.kept.pluginId, path }];
  return {
    materialize: repoEdits(input, repo, [], [], blocks, true),
    notes: [`marker block ${input.kept.pluginId} in ${path}`],
    ops: [],
    roots: [],
  };
}

function repoEdits(
  input: PlanInput,
  repo: RepoContext | null,
  ops: readonly Op[],
  roots: readonly string[],
  blocks: MarkerBlockEdit[],
  always = false,
): AdapterPlan["materialize"] {
  if (input.mode !== "repo-materialize" && !always) {
    return undefined;
  }
  const excludes = repo && repo.output === "excluded" ? excludeEntries(ops, roots, repo.top) : [];
  return { blocks, excludes, repo };
}

async function fileOps(fs: ReadOnlyFs, source: string, dest: string): Promise<Op[]> {
  const content = await fs.readFile(source);
  const { mode } = await fs.lstat(source);
  return [
    {
      content,
      hash: sha256(content),
      kind: "write-file",
      path: dest,
      ...(mode === undefined ? {} : { mode: mode & 0o777 }),
    },
  ];
}

function renamed(rule: CollisionRule | undefined): string | undefined {
  return rule?.action === "rename" ? rule.name : undefined;
}

function assertDestName(name: string): void {
  if (!DEST_NAME.test(name) || resolve("/x", name) !== `/x/${name}`) {
    throw new Error(`Unsafe destination name ${JSON.stringify(name)}`);
  }
}
