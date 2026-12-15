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
import { readFile } from "node:fs/promises";
import { isAbsolute, join, relative, resolve, sep } from "node:path";
import { parse } from "yaml";

import { existsNoFollow, isAbsent, sha256 } from "../adapters/fs.ts";
import type {
  AdapterPlan,
  CollisionRule,
  MarkerBlockEdit,
  Op,
  ReadOnlyFs,
  RepoContext,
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
      (error, stdout) => (error ? reject(error) : resolveRun(stdout)),
    );
  });

/**
 * Read the repository containing `cwd`: work tree root, exclude file,
 * tracked paths and its `ai-skills.yaml` policy.
 *
 * @returns The context, or null when `cwd` is not inside a git work tree
 *   (there is then no index that output could leak into).
 * @throws {Error} When git fails inside a work tree or the policy is malformed.
 */
export async function readRepoContext(
  cwd: string,
  git: GitRunner = runGit,
): Promise<RepoContext | null> {
  let top: string;
  try {
    top = (await git(["rev-parse", "--show-toplevel"], cwd)).trim();
  } catch {
    return null;
  }
  if (top === "") {
    return null;
  }
  const excludeRaw = (await git(["rev-parse", "--git-path", "info/exclude"], cwd)).trim();
  const excludePath = isAbsolute(excludeRaw) ? excludeRaw : resolve(cwd, excludeRaw);
  const listed = await git(["ls-files", "-z", "--full-name"], top);
  const tracked = new Set(listed.split("\0").filter((path) => path !== ""));
  const policy = await readRepoPolicy(top);
  return { collisions: policy.collisions, excludePath, output: policy.output, top, tracked };
}

/**
 * Read `policy.repoMaterialize` and `overrides.collisions` from the work
 * tree's `ai-skills.yaml`. A missing file means excluded output, no answers.
 *
 * @throws {Error} When the file exists but the fields are malformed.
 */
export async function readRepoPolicy(
  top: string,
): Promise<{ output: RepoContext["output"]; collisions: CollisionRule[] }> {
  const path = join(top, REPO_POLICY_FILE);
  let text: string;
  try {
    text = await readFile(path, "utf8");
  } catch (error) {
    if (isAbsent(error)) {
      return { collisions: [], output: "excluded" };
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
  return { collisions, output };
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
  const blocked = new Set<string>();
  for (const op of ops) {
    if (op.kind === "host-exec" || op.kind === "mkdir") {
      continue;
    }
    for (const path of trackedAtOrUnder(repo, op.path)) {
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
            "(set policy.repoMaterialize: committed in the repository's ai-skills.yaml to allow it)"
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
  if (offset === "" || offset.startsWith("..") || isAbsolute(offset)) {
    return offset === "" ? [...repo.tracked] : [];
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
    if (offset === "" || offset.startsWith("..") || isAbsolute(offset)) {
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
 * file to the exclude block). The exclude block then holds the patterns that
 * still name something on disk plus every pattern the plans add; when it
 * ends up empty it is removed. Both edits are `shared` writes: journaled with
 * preimages for rollback and recovery, never recorded as owned.
 *
 * @throws {PolicyBlockedError} When a marker block targets a protected tracked file.
 * @throws {Error} When a marker block was edited or an exclude block is malformed.
 */
export async function finalizeRepoPlans(plans: AdapterPlan[], fs: ReadOnlyFs): Promise<void> {
  const byExclude = new Map<string, { plan: AdapterPlan; repo: RepoContext; adds: string[] }>();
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
        repo: materialize.repo,
      };
      group.adds.push(...materialize.excludes);
      group.plan = plan;
      byExclude.set(materialize.repo.excludePath, group);
    }
  }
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
    const before = await readText(fs, path);
    let after = before ?? "";
    for (const edit of group.edits) {
      after =
        edit.body === null
          ? removeMarkerBlock(after, edit.key, path)
          : upsertMarkerBlock(after, edit.key, edit.body, path);
    }
    if (after === (before ?? "")) {
      continue;
    }
    pushShared(group.plan, path, after);
    if (before === null && repo && repo.output === "excluded") {
      const exclude = byExclude.get(repo.excludePath);
      exclude?.adds.push(excludePattern(relative(repo.top, path).split(sep).join("/"), false));
    }
  }
  for (const [path, group] of byExclude) {
    if (group.repo.output !== "excluded") {
      continue;
    }
    const before = (await readText(fs, path)) ?? "";
    const kept = await presentEntries(before, group.repo.top, fs);
    const after = writeExcludeBlock(before, [...kept, ...group.adds]);
    if (after !== before) {
      pushShared(group.plan, path, after);
    }
  }
}

/**
 * Exclude text after a removal: the block keeps only patterns that still
 * name something on disk, and disappears once none do.
 *
 * @returns The new text, or null when nothing changes.
 */
export async function pruneExcludeBlock(
  repo: RepoContext,
  fs: ReadOnlyFs,
): Promise<{ path: string; content: string } | null> {
  const before = await readText(fs, repo.excludePath);
  if (before === null) {
    return null;
  }
  const after = writeExcludeBlock(before, await presentEntries(before, repo.top, fs));
  return after === before ? null : { content: after, path: repo.excludePath };
}

async function presentEntries(text: string, top: string, fs: ReadOnlyFs): Promise<string[]> {
  const block = readExcludeBlock(text);
  const present: string[] = [];
  for (const entry of block?.entries ?? []) {
    if (await existsNoFollow(fs, join(top, ...patternPath(entry).split("/")))) {
      present.push(entry);
    }
  }
  return present;
}

function pushShared(plan: AdapterPlan, path: string, text: string): void {
  const content = new TextEncoder().encode(text);
  plan.ops.push({ content, hash: sha256(content), kind: "write-file", path, shared: true });
  if (!plan.roots.some((root) => resolve(root) === resolve(path))) {
    plan.roots.push(path);
  }
}

async function readText(fs: ReadOnlyFs, path: string): Promise<string | null> {
  try {
    return new TextDecoder().decode(await fs.readFile(path));
  } catch (error) {
    if (isAbsent(error)) {
      return null;
    }
    throw error;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
