/**
 * The file modes (`user-explode`, `repo-materialize`) over per-role projections.
 *
 * An adapter registers one projection per role it can deliver as files: where
 * that role's entries live on a host, or which shared single file receives it
 * as a marker block. This module turns kept items into ops through any such
 * projection, so a new role needs a projection and no change here.
 */
import { dirname, join, relative, resolve, sep } from "node:path";

import {
  copyTreeOps,
  existsNoFollow,
  nullIfAbsent,
  ownedPathHash,
  sha256,
  walkTree,
} from "../adapters/fs.ts";
import type {
  AdapterPlan,
  CollisionRule,
  HostId,
  KeptItem,
  MarkerBlockEdit,
  Mode,
  Op,
  PlanInput,
  ProjectionRecord,
  ReadOnlyFs,
  RepoContext,
} from "../adapters/types.ts";
import { assertRealDirectories } from "../journal/journal.ts";
import { markerConfigKey } from "./marker-block.ts";
import { aliasKey, collisionTargets, modeScopeGate } from "./plan.ts";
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
  /**
   * Convert one kept item's source file into the bytes the host receives.
   * Without it the source is copied verbatim. It may throw to reject the
   * plan (before any op exists); its record is carried to the receipt.
   */
  render?(item: KeptItem, source: Uint8Array, input: PlanInput): RenderedEntry;
}

/** One kept item as `RoleProjection.render` converts it. */
export interface RenderedEntry {
  /** Appended to the destination name (a file extension). */
  suffix: string;
  content: Uint8Array;
  /** What the conversion cost; the mode layer passes it through unread. */
  record?: ProjectionRecord;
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
  "aliases" | "base" | "materialize" | "notes" | "ops" | "owns" | "projections" | "roots"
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
 * created, one this package owns is replaced (hash-checked), identical
 * unowned content is skipped without claiming it (its projection record is
 * still reported), and anything else, another package's entry included, is
 * rejected unless an `overrides.collisions` answer keeps, skips or renames
 * it. Destinations that differ only in case or Unicode normalization are one
 * destination. A capability with a recorded alias keeps that destination,
 * even after it is renamed.
 *
 * With a complete inventory (`kept.items` present), entries this package
 * installed in the role's directory that it no longer keeps are retired:
 * removed while they hold the installed hash, kept and reported when edited.
 *
 * Every directory from the scope base (the project, or the home at user
 * scope) down to the role's directory must be a real directory, checked here
 * and again when each op applies.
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
  const shared = projection.sharedFile?.(input.host, input.mode) ?? null;
  if (shared !== null) {
    return planSharedFile(projection, input, items, join(base, shared));
  }
  const directory = projection.destination(input.host, input.mode);
  if (directory === null) {
    throw new Error(
      `no ${projection.role} route is recorded for ${input.host} in ${input.mode}; ` +
        "it stays unsupported until host evidence records one",
    );
  }
  const root = join(base, directory);
  // A symlinked role directory (or parent) would redirect writes, and later
  // removals, outside the scope.
  await assertRealDirectories(base, root, input.mode, undefined, (path) =>
    input.fs.lstat(path).catch(nullIfAbsent),
  );
  const repo = input.mode === "repo-materialize" ? (input.options?.repo ?? null) : null;
  const collisions = repo?.collisions ?? [];
  const aliases: Record<string, string> = {};
  const ops: Op[] = [];
  const notes: string[] = [];
  const files: Record<string, string> = {};
  const unresolved: string[] = [];
  const blocked: string[] = [];
  const owned = new Set(input.owned);
  const claimedBy = new Map<string, string>();
  const records: ProjectionRecord[] = [];
  const kept = new Set<string>();
  for (const item of items) {
    const { key, name, rule } = resolveDestination(input, item, collisions);
    // Converted before anything is decided: a rejected conversion stops the
    // plan while it still has no ops.
    const rendered = await renderEntry(projection, input, item);
    const entry = rendered ? `${name}${rendered.suffix}` : name;
    // `guide` and `Guide` are one file on a case-insensitive volume.
    const clash = claimedBy.get(foldName(entry));
    if (clash !== undefined) {
      throw new Error(
        `Capabilities ${clash} and ${item.id} both resolve to destination ${entry}; ` +
          "give one of them a different overrides.collisions rename",
      );
    }
    claimedBy.set(foldName(entry), item.id);
    const dest = join(root, entry);
    assertInside(root, dest);
    kept.add(dest);
    const sourceTree = rendered ? false : (await input.fs.lstat(item.source)).isDirectory();
    let exists = await existsNoFollow(input.fs, dest);
    // A converted entry is owned by the receipt path it was written to, and
    // only when the receipt gives that path to this package.
    let ownsDest =
      owned.has(name) || (rendered !== null && ownRecordedHash(input, dest) !== undefined);
    // Existing entries under another spelling of this name (`Guide.mdc` for
    // `guide.mdc`) are the same destination, on any volume.
    // Every other spelling is checked, even when the exact one exists too.
    let target = dest;
    let replacesVariant = false;
    const unownedVariants: string[] = [];
    for (const variant of await foldedVariants(input.fs, root, entry)) {
      const installed = ownRecordedHash(input, variant);
      if (installed === undefined) {
        unownedVariants.push(variant);
        continue;
      }
      if (!(await distinctFiles(input.fs, variant, dest))) {
        // This package's own entry, the very file under its old spelling
        // (a case-insensitive volume): it is replaced in place while intact.
        if ((await ownedPathHash(input.fs, variant)) !== installed) {
          throw new Error(`Refusing to replace ${variant}: it changed since it was installed`);
        }
        ops.push({ expectHash: installed, kind: "remove-owned", path: variant });
        replacesVariant = true;
        exists = false;
      }
      // This package's entry as a distinct file (a case-sensitive volume) is
      // a rename: the new spelling is written and the old one retires below.
    }
    // On a case-insensitive volume the exact spelling "exists" because it is
    // the sibling itself; only a separate exact file stands beside it.
    let exactBeside = false;
    for (const variant of exists ? unownedVariants : []) {
      if (await distinctFiles(input.fs, variant, dest)) {
        exactBeside = true;
      }
    }
    if (unownedVariants.length > 1 || exactBeside) {
      // Several other spellings, or another spelling beside the exact
      // destination (owned or not, edited or not): replacing or skipping
      // either would leave the other active, so nothing is written until
      // the collision is resolved. An identical sibling never bypasses it.
      unresolved.push(...unownedVariants);
      continue;
    }
    if (unownedVariants.length === 1) {
      // Someone else's entry under another spelling, with no exact
      // destination: the collision rules apply to it as to the destination.
      target = unownedVariants[0]!;
      exists = true;
      ownsDest = false;
    }
    if (!exists && !replacesVariant) {
      // A destination the receipt records but that is gone was deleted by the
      // user, not never installed: recreating it would undo that deletion.
      const recorded = Object.keys(input.options?.ownedHashes ?? {}).filter(
        (path) =>
          (path === dest || path.startsWith(`${dest}${sep}`)) &&
          (rendered === null || ownRecordedHash(input, path) !== undefined),
      );
      if (recorded.length > 0) {
        throw new Error(
          `Refusing to recreate ${dest}: it was deleted since it was installed ` +
            `(${recorded.sort().join(", ")}); remove the plugin to forget it`,
        );
      }
    }
    if (exists) {
      if (!ownsDest) {
        const wanted = rendered
          ? sha256(rendered.content)
          : await ownedPathHash(input.fs, item.source);
        if ((await ownedPathHash(input.fs, target)) === wanted) {
          notes.push(`skipped identical ${target} (not claiming ${item.id} on ${input.host})`);
          // The host still delivers these bytes: their semantic loss is reported.
          if (rendered?.record) {
            records.push(rendered.record);
          }
          continue;
        }
        if (rule?.action === "keep" || rule?.action === "skip") {
          notes.push(`${rule.action} ${target}: overrides.collisions answer for ${item.id}`);
          continue;
        }
        // A tracked destination is the repository's, not a collision to answer.
        const tracked = repo ? trackedAtOrUnder(repo, target) : [];
        if (tracked.length > 0) {
          blocked.push(...tracked);
          continue;
        }
        unresolved.push(target);
        continue;
      }
      const modified = await modifiedOwnedContent(input, dest);
      if (modified.length > 0) {
        // Edited since install: the user's bytes are kept, not replaced.
        throw new Error(
          `Refusing to replace ${dest}: it changed since it was installed (${modified.join(", ")})`,
        );
      }
      ops.push({
        expectHash: await ownedPathHash(input.fs, dest),
        kind: "remove-owned",
        path: dest,
      });
    }
    const itemOps = rendered
      ? [renderedOp(rendered, dest)]
      : sourceTree
        ? await copyTreeOps(input.fs, item.source, dest)
        : await fileOps(input.fs, item.source, dest);
    if (rendered?.record) {
      records.push(rendered.record);
    }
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
  if (input.kept.items !== undefined && projection.render) {
    ops.unshift(...(await retiredEntryOps(input, root, kept, notes)));
  }
  if (repo) {
    await guardTrackedPaths(ops, repo, ownedPathSet(input), input.fs);
  }
  return {
    aliases,
    // The scope base confines every op (and its inverse) at apply time.
    base,
    materialize: repoEdits(input, repo, ops, [root], []),
    notes,
    ops,
    owns: { files, root },
    roots: [root],
    ...(records.length > 0 ? { projections: records } : {}),
  };
}

/**
 * Removals for entries this package installed directly in `root` that the
 * current inventory no longer keeps: only those still holding the installed
 * hash; an edited one is kept and reported, a missing one needs nothing.
 */
async function retiredEntryOps(
  input: PlanInput,
  root: string,
  kept: ReadonlySet<string>,
  notes: string[],
): Promise<Op[]> {
  const ops: Op[] = [];
  // A kept name that differs only in case is a rename: the old spelling
  // retires only when it is a distinct file (a case-sensitive volume), never
  // when both spellings are the same file (a case-insensitive one).
  const keptByFold = new Map([...kept].map((path) => [foldName(path), path]));
  const recorded = Object.keys(input.options?.ownedHashes ?? {})
    .filter((path) => dirname(path) === root && !kept.has(path))
    .sort();
  for (const path of recorded) {
    const installed = ownRecordedHash(input, path);
    if (installed === undefined || !(await existsNoFollow(input.fs, path))) {
      continue;
    }
    const replacement = keptByFold.get(foldName(path));
    if (replacement !== undefined && !(await distinctFiles(input.fs, path, replacement))) {
      continue;
    }
    if ((await ownedPathHash(input.fs, path)) !== installed) {
      notes.push(`kept ${path}: it changed since it was installed`);
      continue;
    }
    ops.push({ expectHash: installed, kind: "remove-owned", path });
  }
  return ops;
}

/**
 * Every existing entry of `root` whose name folds to `entry` but is spelled
 * differently (whether or not `entry` itself exists), sorted. A missing
 * directory has none.
 */
export async function foldedVariants(
  fs: ReadOnlyFs,
  root: string,
  entry: string,
): Promise<string[]> {
  let names: string[];
  try {
    names = (await fs.readdir(root)).map((item) => item.name);
  } catch (error) {
    if (nullIfAbsent(error) === null) {
      return [];
    }
    throw error;
  }
  return names
    .filter((name) => name !== entry && foldName(name) === foldName(entry))
    .sort()
    .map((name) => join(root, name));
}

/**
 * Whether `replacement` is a different file from the existing `path`: it
 * does not exist yet (so the volume tells the spellings apart), or both
 * exist with a different device or inode. Without physical identity the
 * answer is no, so nothing is ever deleted on a guess.
 */
export async function distinctFiles(
  fs: ReadOnlyFs,
  path: string,
  replacement: string,
): Promise<boolean> {
  const other = await fs.lstat(replacement).catch(nullIfAbsent);
  if (other === null) {
    return true;
  }
  const own = await fs.lstat(path);
  if (own.ino === undefined || other.ino === undefined) {
    return false;
  }
  return own.ino !== other.ino || own.dev !== other.dev;
}

/**
 * The hash this package's receipt records for `path`, or undefined when the
 * receipt does not give `path` to this package.
 */
function ownRecordedHash(input: Pick<PlanInput, "kept" | "options">, path: string) {
  const hash = input.options?.ownedHashes?.[path];
  return hash !== undefined && input.options?.ownerOf?.[path] === input.kept.pluginId
    ? hash
    : undefined;
}

/** Case- and normalization-insensitive form of a destination name or path. */
function foldName(name: string): string {
  return name.normalize("NFC").toLowerCase();
}

/**
 * Convert one item through the projection's `render`, or null to copy it.
 *
 * @throws {Error} When a converted item's source is not a single regular file.
 */
async function renderEntry(
  projection: RoleProjection,
  input: PlanInput,
  item: KeptItem,
): Promise<RenderedEntry | null> {
  if (!projection.render) {
    return null;
  }
  const info = await input.fs.lstat(item.source);
  if (!info.isFile()) {
    throw new Error(`${item.id}: a converted entry needs one regular source file (${item.source})`);
  }
  const rendered = projection.render(item, await input.fs.readFile(item.source), input);
  if (rendered.suffix !== "" && !/^\.[a-z0-9]+$/.test(rendered.suffix)) {
    throw new Error(`${item.id}: unsafe destination suffix ${JSON.stringify(rendered.suffix)}`);
  }
  return rendered;
}

function renderedOp(rendered: RenderedEntry, dest: string): Op {
  return {
    content: rendered.content,
    hash: sha256(rendered.content),
    kind: "write-file",
    mode: 0o644,
    path: dest,
  };
}

function assertInside(root: string, path: string): void {
  if (!resolve(path).startsWith(`${resolve(root)}${sep}`)) {
    throw new Error(`Destination ${path} leaves ${root}`);
  }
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
    await guardTrackedPaths(ops, repo, ownedPathSet(input), input.fs);
  }
  return repoEdits(input, repo, ops, roots, []);
}

/**
 * Destination name for one capability: its recorded alias, else an
 * `overrides.collisions` rename answer (bare or qualified ID), else its name.
 *
 * @returns The alias key, the destination name and the matching answer.
 * @throws {Error} When the name could leave the destination directory.
 */
export function resolveDestination(
  input: Pick<PlanInput, "host" | "kept" | "options">,
  item: Pick<KeptItem, "id" | "name" | "role">,
  collisions: readonly CollisionRule[],
): { key: string; name: string; rule: CollisionRule | undefined } {
  const owner = input.kept.pluginId;
  const key = aliasKey(owner, input.host, item.role, item.id);
  const rule = collisions.find((candidate) =>
    collisionTargets(candidate.capability, {
      id: item.id,
      owner,
      role: item.role,
      ...(input.kept.publisher === undefined ? {} : { publisher: input.kept.publisher }),
    }),
  );
  const name = input.options?.aliases?.[key] ?? renamed(rule) ?? item.name;
  assertDestName(name);
  return { key, name, rule };
}

/**
 * Files under an owned destination that no longer match the hash the receipt
 * recorded, that the receipt never recorded (extra files), or that the
 * receipt recorded but are gone. Without receipt hashes (a legacy lock)
 * nothing can be compared and nothing is reported.
 */
export async function modifiedOwnedContent(
  input: Pick<PlanInput, "fs" | "options">,
  dest: string,
): Promise<string[]> {
  const recorded = input.options?.ownedHashes;
  if (recorded === undefined) {
    return [];
  }
  const info = await input.fs.lstat(dest);
  const entries = info.isDirectory()
    ? (await walkTree(input.fs, dest))
        .filter((entry) => entry.kind !== "dir")
        .map((entry) => join(dest, entry.relative))
    : [dest];
  const modified: string[] = [];
  for (const path of entries) {
    // Unrecorded (extra) files and changed ones both count.
    if (recorded[path] !== (await ownedPathHash(input.fs, path))) {
      modified.push(path);
    }
  }
  // An installed file the user deleted counts too: replacing the directory
  // would silently bring it back.
  const present = new Set(entries);
  for (const path of Object.keys(recorded)) {
    // The destination itself counts: a recorded file now a directory is gone.
    if ((path === dest || path.startsWith(`${dest}${sep}`)) && !present.has(path)) {
      modified.push(path);
    }
  }
  return modified.sort();
}

function ownedPathSet(input: Pick<PlanInput, "options">): Set<string> {
  return new Set(Object.keys(input.options?.ownedHashes ?? {}));
}

async function planSharedFile(
  projection: RoleProjection,
  input: PlanInput,
  items: readonly KeptItem[],
  path: string,
): Promise<FilePlanParts> {
  const consentKey = markerConfigKey(path, input.kept.pluginId);
  const recorded = input.options?.markerBlocks?.[consentKey];
  const created = input.options?.createdShared?.includes(consentKey) ?? false;
  if (items.length === 0) {
    // A complete inventory without this role retires its block.
    if (input.kept.items === undefined || recorded === undefined) {
      return { notes: [], ops: [], roots: [] };
    }
    const repo = input.mode === "repo-materialize" ? (input.options?.repo ?? null) : null;
    return {
      base: fileModeBase(input),
      materialize: repoEdits(
        input,
        repo,
        [],
        [],
        [
          {
            body: null,
            expected: recorded,
            key: input.kept.pluginId,
            path,
            ...(created ? { created: true } : {}),
          },
        ],
        true,
      ),
      notes: [`retire marker block ${input.kept.pluginId} in ${path}`],
      ops: [],
      roots: [],
    };
  }
  // A block the receipt already records was consented to; updates replay that.
  if (!input.options?.allowMarkerBlock && recorded === undefined) {
    throw new Error(
      `${path} is a shared file; a managed marker block is written only with ` +
        "--allow-marker-block (or a persisted override)",
    );
  }
  const parts: string[] = [];
  const records: ProjectionRecord[] = [];
  for (const item of [...items].sort((left, right) => (left.id < right.id ? -1 : 1))) {
    const rendered = await renderEntry(projection, input, item);
    if (rendered?.record) {
      records.push(rendered.record);
    }
    const content = rendered ? rendered.content : await input.fs.readFile(item.source);
    parts.push(new TextDecoder().decode(content));
  }
  const body = parts.map((part) => (part.endsWith("\n") ? part : `${part}\n`)).join("\n");
  const repo = input.mode === "repo-materialize" ? (input.options?.repo ?? null) : null;
  const blocks: MarkerBlockEdit[] = [
    {
      body,
      expected: recorded ?? null,
      key: input.kept.pluginId,
      path,
      ...(created ? { created: true } : {}),
    },
  ];
  return {
    base: fileModeBase(input),
    materialize: repoEdits(input, repo, [], [], blocks, true),
    notes: [`marker block ${input.kept.pluginId} in ${path}`],
    ops: [],
    roots: [],
    ...(records.length > 0 ? { projections: records } : {}),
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
  const entries = repo ? excludeEntries(ops, roots, repo.top) : [];
  return repo?.output === "committed"
    ? { blocks, excludes: [], released: entries, repo }
    : { blocks, excludes: entries, repo };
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
