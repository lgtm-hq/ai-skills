/**
 * `repo-materialize`: deliver files into a repository without touching what
 * the repository tracks (ADR 0010, #581).
 *
 * Excluded output (the default) may only create new untracked paths and lists
 * them in a managed block of the repository's exclude file. Committed output
 * needs the repository's own `ai-skills.yaml` to declare
 * `policy.repoMaterialize: committed`, and may then rewrite tracked files the
 * receipt owns. Everything here works on plan ops, never on role names.
 */
import { execFile } from "node:child_process";
import { lstat, readFile } from "node:fs/promises";
import { dirname, isAbsolute, join, relative, resolve, sep } from "node:path";
import { parse } from "yaml";

import { existsNoFollow, isAbsent, nodeReadOnlyFs, sha256 } from "../adapters/fs.ts";
import { SEMANTIC_FIELDS } from "../adapters/types.ts";
import { ACCEPTANCE_CAPABILITY } from "../roles/semantics.ts";
import type {
  AdapterPlan,
  CollisionRule,
  MarkerBlockEdit,
  Op,
  ProjectionAcceptance,
  ReadOnlyFs,
  RepoContext,
  SemanticField,
} from "../adapters/types.ts";
import { excludePattern, patternPath, readExcludeBlock, writeExcludeBlock } from "./git-exclude.ts";
import { removeMarkerBlock, upsertMarkerBlock } from "./marker-block.ts";

/** Repository policy file read from the work tree root. */
export const REPO_POLICY_FILE = "ai-skills.yaml";

/** A plan would change content the repository policy protects. */
export class PolicyBlockedError extends Error {
  readonly state = "policy-blocked" as const;
  readonly paths: string[];

  constructor(reason: string, paths: string[]) {
    super(`policy-blocked: ${reason}: ${paths.join(", ")}`);
    this.name = "PolicyBlockedError";
    this.paths = paths;
  }
}

/** Runs git; injectable so tests can fail it. */
export type GitRunner = (args: string[], cwd: string) => Promise<string>;

/**
 * Run git with repository discovery from `cwd` alone.
 *
 * Variables that redirect discovery (set inside git hooks, for example) are
 * dropped so the repository read is always the one containing the project.
 */
export const runGit: GitRunner = (args, cwd) =>
  new Promise((resolveRun, reject) => {
    const env = Object.fromEntries(
      Object.entries(process.env).filter(
        ([name]) =>
          !["GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_PREFIX"].includes(
            name,
          ),
      ),
    );
    execFile(
      "git",
      args,
      { cwd, encoding: "utf8", env, maxBuffer: 256 * 1024 * 1024 },
      (error, stdout, stderr) =>
        error
          ? reject(new Error(`git ${args.join(" ")} failed in ${cwd}: ${stderr || error.message}`))
          : resolveRun(stdout),
    );
  });

/**
 * Whether `offset` (from `relative(base, path)`) names `base` itself or a path
 * below it. Compares whole components, so `..demo` is inside and `..` is not.
 */
export function isWithin(offset: string): boolean {
  return offset !== ".." && !offset.startsWith(`..${sep}`) && !isAbsolute(offset);
}

/**
 * Read the repository containing `cwd`: work tree root, exclude file,
 * tracked paths, the work trees sharing the exclude file and its
 * `ai-skills.yaml` policy.
 *
 * @returns The context, or null only when no `.git` entry exists at `cwd` or
 *   above it (there is then no index that output could leak into).
 * @throws {Error} When `cwd` is inside a repository but git cannot read it
 *   (git missing, `safe.directory` refusal, corruption) or the policy is
 *   malformed: repository protection is never silently dropped.
 */
export async function readRepoContext(
  cwd: string,
  git: GitRunner = runGit,
): Promise<RepoContext | null> {
  if (!(await hasGitAncestor(resolve(cwd)))) {
    return null;
  }
  // Only git's line terminator is dropped: a path may end in spaces.
  const top = (await git(["rev-parse", "--show-toplevel"], cwd)).replace(/\r?\n$/, "");
  if (top === "") {
    throw new Error(`git found no work tree for ${cwd}; repo-materialize needs one`);
  }
  const excludeRaw = (await git(["rev-parse", "--git-path", "info/exclude"], cwd)).replace(
    /\r?\n$/,
    "",
  );
  const excludePath = isAbsolute(excludeRaw) ? excludeRaw : resolve(cwd, excludeRaw);
  const listed = await git(["ls-files", "-z", "--full-name"], top);
  const tracked = new Set(listed.split("\0").filter((path) => path !== ""));
  // `-z` keeps paths verbatim (no core.quotePath escaping or quoting).
  const worktrees = (await git(["worktree", "list", "--porcelain", "-z"], top))
    .split("\0")
    .filter((line) => line.startsWith("worktree "))
    .map((line) => line.slice("worktree ".length));
  const policy = await readRepoPolicy(top);
  return {
    collisions: policy.collisions,
    excludePath,
    output: policy.output,
    projection: policy.projection,
    top,
    tracked,
    worktrees: worktrees.includes(top) ? worktrees : [top, ...worktrees],
  };
}

async function hasGitAncestor(start: string): Promise<boolean> {
  for (let current = start; ; current = dirname(current)) {
    try {
      await lstat(join(current, ".git"));
      return true;
    } catch (error) {
      if (!isAbsent(error)) {
        throw error;
      }
    }
    if (dirname(current) === current) {
      return false;
    }
  }
}

/**
 * Read `policy.repoMaterialize`, `overrides.collisions` and
 * `overrides.projection` from the work tree's `ai-skills.yaml`. A missing
 * file means excluded output and no answers.
 *
 * @throws {Error} When the file exists but the fields are malformed.
 */
export async function readRepoPolicy(top: string): Promise<{
  output: RepoContext["output"];
  collisions: CollisionRule[];
  projection: ProjectionAcceptance[];
}> {
  const path = join(top, REPO_POLICY_FILE);
  let text: string;
  try {
    // The repository's answers come from the repository: a symlink could
    // borrow them from anywhere, so only a regular file is read.
    const info = await lstat(path);
    if (!info.isFile()) {
      throw new Error(
        `${path} must be a regular file in the repository (found a ` +
          `${info.isSymbolicLink() ? "symlink" : "non-file"}); its policy and answers are not read`,
      );
    }
    text = await readFile(path, "utf8");
  } catch (error) {
    if (isAbsent(error)) {
      return { collisions: [], output: "excluded", projection: [] };
    }
    throw error;
  }
  const document = parse(text, { uniqueKeys: true }) as unknown;
  const record = isRecord(document) ? document : {};
  const policy = isRecord(record.policy) ? record.policy : {};
  const output = policy.repoMaterialize ?? "excluded";
  if (output !== "excluded" && output !== "committed") {
    throw new Error(`${path}: policy.repoMaterialize must be excluded or committed`);
  }
  const overrides = isRecord(record.overrides) ? record.overrides : {};
  const raw = overrides.collisions ?? [];
  if (!Array.isArray(raw)) {
    throw new Error(`${path}: overrides.collisions must be a list`);
  }
  const collisions = raw.map((item, index): CollisionRule => {
    if (
      !isRecord(item) ||
      typeof item.capability !== "string" ||
      !["keep", "rename", "skip"].includes(String(item.action)) ||
      (item.action === "rename" && typeof item.name !== "string")
    ) {
      throw new Error(
        `${path}: overrides.collisions[${index}] needs capability, action keep|rename|skip ` +
          "and a name for rename",
      );
    }
    return {
      action: item.action as CollisionRule["action"],
      capability: item.capability,
      ...(typeof item.name === "string" ? { name: item.name } : {}),
    };
  });
  return { collisions, output, projection: parseAcceptances(overrides.projection, path) };
}

/**
 * Parse `overrides.projection`: each entry names exactly one fully qualified
 * capability (`<publisher>/<package>:<role>/<id>`) and one semantic field
 * whose loss the repository accepts. Anything looser (a bare or package-only
 * ID, a resource, an unknown key) is refused rather than read as consent,
 * matching the manifest schema and the engine's validator.
 *
 * @throws {Error} When the list or an entry is malformed.
 */
function parseAcceptances(raw: unknown, path: string): ProjectionAcceptance[] {
  if (raw === undefined || raw === null) {
    return [];
  }
  if (!Array.isArray(raw)) {
    throw new Error(`${path}: overrides.projection must be a list`);
  }
  return raw.map((item, index): ProjectionAcceptance => {
    const unexpected = isRecord(item)
      ? Object.keys(item).filter(
          (key) => key !== "capability" && key !== "field" && !key.startsWith("x-"),
        )
      : [];
    if (
      !isRecord(item) ||
      typeof item.capability !== "string" ||
      !ACCEPTANCE_CAPABILITY.test(item.capability) ||
      !(SEMANTIC_FIELDS as readonly unknown[]).includes(item.field) ||
      unexpected.length > 0
    ) {
      throw new Error(
        `${path}: overrides.projection[${index}] needs exactly a fully qualified capability ` +
          `(<publisher>/<package>:<role>/<id>) and a field (${SEMANTIC_FIELDS.join(", ")})` +
          (unexpected.length > 0 ? `; unexpected ${unexpected.sort().join(", ")}` : ""),
      );
    }
    return { capability: item.capability, field: item.field as SemanticField };
  });
}

/**
 * Refuse plan ops that would change a tracked path the policy protects.
 *
 * Excluded output never writes, links over or removes a tracked path.
 * Committed output may, but only for paths the receipt owns or that do not
 * exist yet. Creating directories never changes tracked content.
 *
 * @throws {PolicyBlockedError} Naming every protected path the ops touch.
 */
export async function guardTrackedPaths(
  ops: readonly Op[],
  repo: RepoContext,
  ownedPaths: ReadonlySet<string>,
  fs: ReadOnlyFs,
): Promise<void> {
  const paths = ops.flatMap((op) =>
    op.kind === "host-exec" || op.kind === "mkdir" ? [] : [op.path],
  );
  await guardTrackedRemovals(paths, repo, ownedPaths, fs);
}

/**
 * Refuse changing or removing `paths` (files or directories) when the policy
 * protects a tracked path at or below one of them; see `guardTrackedPaths`.
 *
 * @throws {PolicyBlockedError} Naming every protected path.
 */
export async function guardTrackedRemovals(
  paths: readonly string[],
  repo: RepoContext,
  ownedPaths: ReadonlySet<string>,
  fs: ReadOnlyFs,
): Promise<void> {
  const blocked = new Set<string>();
  for (const target of paths) {
    for (const path of trackedAtOrUnder(repo, target)) {
      const absolute = join(repo.top, ...path.split("/"));
      if (
        repo.output === "excluded" ||
        !(ownedPaths.has(absolute) || !(await existsNoFollow(fs, absolute)))
      ) {
        blocked.add(path);
      }
    }
  }
  if (blocked.size > 0) {
    throw new PolicyBlockedError(
      repo.output === "excluded"
        ? "excluded repo-materialize never modifies tracked files " +
            "(untrack them, or set policy.repoMaterialize: committed in the repository's " +
            "ai-skills.yaml)"
        : "committed repo-materialize only rewrites tracked files the receipt owns",
      [...blocked].sort(),
    );
  }
}

/**
 * Tracked paths (relative, POSIX) at `path` or below it.
 */
export function trackedAtOrUnder(repo: RepoContext, path: string): string[] {
  const offset = relative(repo.top, resolve(path));
  if (offset === "") {
    return [...repo.tracked];
  }
  if (!isWithin(offset)) {
    return [];
  }
  const posix = offset.split(sep).join("/");
  const hits: string[] = [];
  for (const tracked of repo.tracked) {
    if (tracked === posix || tracked.startsWith(`${posix}/`)) {
      hits.push(tracked);
    }
  }
  return hits;
}

/**
 * Exclude patterns for what the ops create: each root's direct child an op
 * writes under, as a directory pattern unless the op writes that path itself.
 */
export function excludeEntries(
  ops: readonly Op[],
  roots: readonly string[],
  top: string,
): string[] {
  const entries = new Set<string>();
  const resolvedRoots = roots.map((root) => resolve(root));
  for (const op of ops) {
    if (op.kind === "host-exec" || op.kind === "remove-owned") {
      continue;
    }
    if (op.kind === "write-file" && op.shared) {
      continue;
    }
    const path = resolve(op.path);
    const root = resolvedRoots.find((candidate) => path.startsWith(`${candidate}${sep}`));
    if (root === undefined) {
      continue;
    }
    const [first] = path.slice(root.length + 1).split(sep);
    const entry = join(root, first!);
    const offset = relative(top, entry);
    if (offset === "" || !isWithin(offset)) {
      continue;
    }
    const directory = op.kind === "mkdir" || entry !== path;
    entries.add(excludePattern(offset.split(sep).join("/"), directory));
  }
  return [...entries].sort();
}

/**
 * Merge the repository edits of one transaction's plans into one journaled
 * op per shared file, appended to the last plan that asked for them.
 *
 * Marker blocks are applied first (a block that creates its file adds that
 * file to the exclude block), each checked against the hash the receipt
 * recorded. The exclude block then holds the patterns any work tree sharing
 * the exclude file still needs, plus every pattern the plans add; when it
 * ends up empty it is removed. Both edits are `shared` writes: journaled with
 * preimages for rollback and recovery, never recorded as owned, and refused
 * at write time when the file changed after it was read here.
 *
 * @throws {PolicyBlockedError} When a marker block targets a protected tracked file.
 * @throws {Error} When a marker block was edited or an exclude block is malformed.
 */
export async function finalizeRepoPlans(plans: AdapterPlan[], fs: ReadOnlyFs): Promise<void> {
  const byExclude = new Map<
    string,
    { plan: AdapterPlan; repo: RepoContext; adds: string[]; released: string[] }
  >();
  const blockFiles = new Map<string, { plan: AdapterPlan; edits: MarkerBlockEdit[] }>();
  for (const plan of plans) {
    const materialize = plan.materialize;
    if (!materialize) {
      continue;
    }
    for (const edit of materialize.blocks) {
      const group = blockFiles.get(edit.path) ?? { edits: [], plan };
      group.edits.push(edit);
      group.plan = plan;
      blockFiles.set(edit.path, group);
    }
    if (materialize.repo) {
      const group = byExclude.get(materialize.repo.excludePath) ?? {
        adds: [],
        plan,
        released: [],
        repo: materialize.repo,
      };
      group.adds.push(...materialize.excludes);
      group.released.push(...(materialize.released ?? []));
      group.plan = plan;
      byExclude.set(materialize.repo.excludePath, group);
    }
  }
  // Generated shared files a retirement empties are removed (their exclude
  // pattern then follows the planned final state below).
  for (const [path, group] of blockFiles) {
    const repo = group.plan.materialize?.repo ?? null;
    // Marker-block consent never bypasses the tracked-file guard; committed
    // output may edit a tracked shared file because the block is opt-in.
    if (repo?.output === "excluded" && trackedAtOrUnder(repo, path).length > 0) {
      throw new PolicyBlockedError(
        "excluded repo-materialize never modifies tracked files, marker blocks included",
        trackedAtOrUnder(repo, path),
      );
    }
    const before = await readShared(fs, path, "utf8");
    let after = before?.text ?? "";
    for (const edit of group.edits) {
      after =
        edit.body === null
          ? removeMarkerBlock(after, edit.key, path, edit.expected)
          : upsertMarkerBlock(after, edit.key, edit.body, path, edit.expected);
      if (before === null && edit.body !== null) {
        // The receipt remembers the file is generated, for its removal later.
        edit.created = true;
      }
    }
    if (after === (before?.text ?? "")) {
      continue;
    }
    if (after === "" && before !== null && group.edits.some((edit) => edit.created)) {
      // Nothing but the gateway's blocks was ever in it: the file goes too.
      group.plan.ops.push({ expectHash: before.hash, kind: "remove-owned", path });
      if (!group.plan.roots.some((root) => resolve(root) === resolve(path))) {
        group.plan.roots.push(path);
      }
      continue;
    }
    pushShared(group.plan, path, before?.hash ?? null, encodeAs(after, "utf8"), true);
    if (before === null && repo && repo.output === "excluded") {
      const exclude = byExclude.get(repo.excludePath);
      exclude?.adds.push(excludePattern(relative(repo.top, path).split(sep).join("/"), false));
    }
  }
  for (const [path, group] of byExclude) {
    const before = await readShared(fs, path, "latin1");
    // Needed patterns follow this work tree's planned final state (a path
    // this transaction removes is gone here) and the live paths of every
    // other work tree sharing the exclude file (which still need hiding).
    let kept = await neededEntries(
      before?.text ?? "",
      group.repo,
      fs,
      plannedRemovals(plans, group.repo.top),
    );
    if (group.repo.output === "committed") {
      // Output an earlier excluded install hid is committed now: its patterns
      // must go, unless another work tree sharing this exclude file still has
      // that output, which the switch would expose there.
      const released = new Set(group.released.map(patternPath));
      const others = group.repo.worktrees.filter((tree) => tree !== group.repo.top);
      const dropped = kept.filter((entry) => released.has(patternPath(entry)));
      for (const entry of dropped) {
        const parts = patternPath(entry).split("/");
        for (const tree of others) {
          if (await existsNoFollow(fs, join(tree, ...parts))) {
            throw new Error(
              `Cannot switch ${group.repo.top} to committed output: the exclude pattern ` +
                `${entry} still hides output in work tree ${tree}; remove or commit it there first`,
            );
          }
        }
      }
      kept = kept.filter((entry) => !released.has(patternPath(entry)));
    }
    const after = writeExcludeBlock(before?.text ?? "", [...kept, ...group.adds].map(toLatin1));
    if (after !== (before?.text ?? "")) {
      pushShared(group.plan, path, before?.hash ?? null, encodeAs(after, "latin1"));
    }
  }
}

/**
 * Exclude text after a removal: the block keeps the patterns any work tree
 * sharing the exclude file still needs, and disappears once none do.
 *
 * @returns The new text with the hash of the text it replaces, or null when
 *   nothing changes.
 */
export async function pruneExcludeBlock(
  repo: RepoContext,
  fs: ReadOnlyFs,
): Promise<{ path: string; content: Uint8Array; expectHash: string } | null> {
  const before = await readShared(fs, repo.excludePath, "latin1");
  if (before === null) {
    return null;
  }
  const after = writeExcludeBlock(
    before.text,
    (await neededEntries(before.text, repo, fs)).map(toLatin1),
  );
  return after === before.text
    ? null
    : { content: encodeAs(after, "latin1"), expectHash: before.hash, path: repo.excludePath };
}

/**
 * Generated paths in this work tree that git would still show as untracked
 * (a `.gitignore` negation can override the exclude file, for example).
 *
 * @returns Paths, relative to the work tree, that are visible to git.
 */
export async function exposedOutput(
  repo: RepoContext,
  fs: ReadOnlyFs,
  git: GitRunner = runGit,
): Promise<string[]> {
  if (repo.output !== "excluded") {
    return [];
  }
  const text = (await readShared(fs, repo.excludePath, "latin1"))?.text ?? "";
  const paths: string[] = [];
  for (const entry of blockEntries(text)) {
    const path = patternPath(entry);
    if (await existsNoFollow(fs, join(repo.top, ...path.split("/")))) {
      paths.push(path);
    }
  }
  if (paths.length === 0) {
    return [];
  }
  const status = await git(
    ["status", "--porcelain=v1", "-z", "--untracked-files=all", "--", ...paths],
    repo.top,
  );
  return status
    .split("\0")
    .filter((line) => line.startsWith("?? "))
    .map((line) => line.slice(3))
    .sort();
}

/**
 * Paths (relative to the work tree, POSIX) the managed exclude block lists.
 */
export async function managedExcludePaths(repo: RepoContext, fs: ReadOnlyFs): Promise<Set<string>> {
  const text = (await readShared(fs, repo.excludePath, "latin1"))?.text ?? "";
  return new Set(blockEntries(text).map(patternPath));
}

/**
 * The pre-commit check every transaction writing excluded output runs:
 * output git would still show (an ignore rule re-includes it) fails the
 * transaction, which then rolls back. Recovery cannot repeat it, so such a
 * transaction is compensated rather than rolled forward after a crash.
 *
 * @returns The `verify` step, or undefined when the output is not excluded.
 */
export function hiddenOutputCheck(
  repo: RepoContext | null,
  git: GitRunner = runGit,
): (() => Promise<void>) | undefined {
  if (repo?.output !== "excluded") {
    return undefined;
  }
  return async () => {
    const exposed = await exposedOutput(repo, nodeReadOnlyFs, git);
    if (exposed.length > 0) {
      throw new PolicyBlockedError(
        "excluded output would be visible to git (an ignore rule re-includes it)",
        exposed,
      );
    }
  };
}

/**
 * Patterns of the current block that still name something in any work tree
 * sharing the exclude file.
 */
async function neededEntries(
  text: string,
  repo: RepoContext,
  fs: ReadOnlyFs,
  gone: ReadonlySet<string> = new Set(),
): Promise<string[]> {
  const present: string[] = [];
  for (const entry of blockEntries(text)) {
    const parts = patternPath(entry).split("/");
    for (const tree of repo.worktrees) {
      const target = join(tree, ...parts);
      if (resolve(tree) === resolve(repo.top) && gone.has(resolve(target))) {
        continue;
      }
      if (await existsNoFollow(fs, target)) {
        present.push(entry);
        break;
      }
    }
  }
  return present;
}

/**
 * Paths under `top` the plans remove and do not write again: gone once the
 * transaction commits.
 */
function plannedRemovals(plans: readonly AdapterPlan[], top: string): Set<string> {
  const removed = new Set<string>();
  const written: string[] = [];
  const root = resolve(top);
  for (const plan of plans) {
    for (const op of plan.ops) {
      if (op.kind === "host-exec") {
        continue;
      }
      const path = resolve(op.path);
      if (path !== root && !path.startsWith(`${root}${sep}`)) {
        continue;
      }
      if (op.kind === "remove-owned") {
        removed.add(path);
      } else {
        written.push(path);
      }
    }
  }
  return new Set(
    [...removed].filter(
      (path) => !written.some((write) => write === path || write.startsWith(`${path}${sep}`)),
    ),
  );
}

function pushShared(
  plan: AdapterPlan,
  path: string,
  beforeHash: string | null,
  content: Uint8Array,
  confined = false,
): void {
  plan.ops.push({
    ...(confined ? { confined: true as const } : {}),
    content,
    // The hash of the bytes as read, so an edit in between fails the write.
    expectHash: beforeHash,
    hash: sha256(content),
    kind: "write-file",
    path,
    shared: true,
  });
  if (!plan.roots.some((root) => resolve(root) === resolve(path))) {
    plan.roots.push(path);
  }
}

/**
 * A shared file's text with the sha256 of its raw bytes, or null when absent.
 *
 * `latin1` maps every byte to one character, so text outside the managed
 * block round-trips byte for byte whatever its encoding (exclude files need
 * not be UTF-8). `utf8` (marker-block files) is decoded strictly with a
 * byte-order mark kept; invalid UTF-8 is refused rather than rewritten.
 *
 * @throws {Error} When a `utf8` file is not valid UTF-8.
 */
export async function readShared(
  fs: ReadOnlyFs,
  path: string,
  encoding: "latin1" | "utf8",
): Promise<{ text: string; hash: string } | null> {
  let bytes: Uint8Array;
  try {
    bytes = await fs.readFile(path);
  } catch (error) {
    if (isAbsent(error)) {
      return null;
    }
    throw error;
  }
  if (encoding === "latin1") {
    return { hash: sha256(bytes), text: Buffer.from(bytes).toString("latin1") };
  }
  try {
    return {
      hash: sha256(bytes),
      text: new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes),
    };
  } catch {
    throw new Error(`${path} is not valid UTF-8; refusing to edit its ai-skills block`);
  }
}

/**
 * Bytes of shared-file text read with `readShared` in the same encoding.
 */
export function encodeAs(text: string, encoding: "latin1" | "utf8"): Uint8Array {
  return encoding === "latin1"
    ? new Uint8Array(Buffer.from(text, "latin1"))
    : new TextEncoder().encode(text);
}

/** A UTF-8 pattern as the byte-per-character text of a `latin1` read. */
function toLatin1(text: string): string {
  return Buffer.from(text, "utf8").toString("latin1");
}

/** Managed-block patterns (UTF-8) of exclude text read as `latin1`. */
function blockEntries(text: string): string[] {
  return (readExcludeBlock(text)?.entries ?? []).map((entry) =>
    Buffer.from(entry, "latin1").toString("utf8"),
  );
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
