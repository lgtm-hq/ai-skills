import { mkdir, mkdtemp, readFile, realpath, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";

import type { AdapterPlan, Mode } from "../../lib/adapters/types.ts";
import { removeSkills, updateSkills } from "../../lib/gateway-commands.ts";
import { scopeStateDir } from "../../lib/journal/receipts.ts";
import { install } from "../../lib/install.ts";
import type { JournalHooks } from "../../lib/journal/recover.ts";
import { runGit } from "../../lib/modes/repo.ts";

/** Throwaway identity and transport settings for fixture repositories. */
const GIT_CONFIG = [
  "-c",
  "user.name=ai-skills test",
  "-c",
  "user.email=test@example.invalid",
  "-c",
  "commit.gpgsign=false",
  "-c",
  "init.defaultBranch=main",
  "-c",
  "protocol.file.allow=always",
];

/** Skills of the fixture plugin; `install` derives the plugin ID from the first. */
export const REPO_SKILLS = ["zeta-alpha", "zeta-beta"];

/** Hosts the fixture delivers to: two file-mode lanes sharing one store. */
export const REPO_AGENTS = ["codex", "cursor"];

/** A home, a git repository and local skill sources. */
export interface RepoWorld {
  root: string;
  home: string;
  repo: string;
  sources: Record<string, string>;
  profile: string;
}

/**
 * Run git in `cwd` with the fixture identity.
 */
export function git(cwd: string, ...args: string[]): Promise<string> {
  return runGit([...GIT_CONFIG, ...args], cwd);
}

/**
 * Create a repository at `dir` holding `files`, recorded in one revision.
 */
export async function initRepo(dir: string, files: Record<string, string>): Promise<void> {
  await mkdir(dir, { recursive: true });
  await git(dir, "init", "-q");
  await writeFiles(dir, files);
  await git(dir, "add", "-A");
  await git(dir, "commit", "-q", "-m", "fixture");
}

/**
 * Write `files` (relative paths) under `dir`.
 */
export async function writeFiles(dir: string, files: Record<string, string>): Promise<void> {
  for (const [path, content] of Object.entries(files)) {
    await mkdir(dirname(join(dir, path)), { recursive: true });
    await writeFile(join(dir, path), content);
  }
}

/**
 * Create a world whose repository tracks `tracked` (plus a README).
 */
export async function createRepoWorld(tracked: Record<string, string> = {}): Promise<RepoWorld> {
  const root = await realpath(await mkdtemp(join(tmpdir(), "ai-skills-repo-")));
  const world: RepoWorld = {
    home: join(root, "home"),
    profile: join(root, "config", "selection.yaml"),
    repo: join(root, "repo"),
    root,
    sources: {},
  };
  await mkdir(world.home, { recursive: true });
  await initRepo(world.repo, { "README.md": "# fixture\n", ...tracked });
  for (const skill of REPO_SKILLS) {
    const dir = join(root, "sources", skill);
    await writeFiles(dir, { "SKILL.md": `# ${skill}\n`, "docs/guide.md": `${skill} guide\n` });
    world.sources[skill] = dir;
  }
  return world;
}

/**
 * Remove a world.
 */
export function dropRepoWorld(world: RepoWorld): Promise<void> {
  return rm(world.root, { force: true, recursive: true });
}

/**
 * Install the fixture plugin into `cwd` (default: the repository root).
 */
export async function installInto(
  world: RepoWorld,
  options: {
    cwd?: string;
    mode?: Mode | null;
    agents?: string[];
    /** Skills to install; the plugin ID is the first one. */
    skills?: string[];
    /** Plugin (bundle) ID; defaults to the first skill. */
    bundle?: string;
    /** `--copy`: real directories instead of store links. */
    copy?: boolean;
    /** Sources to install from (default: the world's zeta skills). */
    sources?: Record<string, string>;
    journal?: JournalHooks;
    warn?: (message: string) => void;
    /** Compose only: receives the plans instead of applying them. */
    inspect?: (plans: AdapterPlan[]) => void;
  } = {},
): Promise<void> {
  await install(
    {
      agents: options.agents ?? REPO_AGENTS,
      bundle: options.bundle ?? null,
      copy: options.copy ?? false,
      global: false,
      mode: options.mode === undefined ? "repo-materialize" : options.mode,
      onConflict: null,
      project: true,
      skills: options.skills ?? REPO_SKILLS,
      vendor: null,
      yes: true,
    },
    async () => {
      throw new Error("skills CLI must not run");
    },
    () => new Date("2026-12-15T00:00:00.000Z"),
    { cwd: options.cwd ?? world.repo, home: world.home },
    {
      ...(options.inspect ? { dryRun: options.inspect } : {}),
      ...(options.journal ? { journal: options.journal } : {}),
      profilePath: world.profile,
      sourceRoot: null,
      sourceSkills: options.sources ?? world.sources,
      warn: options.warn ?? (() => {}),
    },
  );
}

/**
 * Local sources for the real `raycast` bundle plus a retired extra skill.
 */
export async function raycastSources(world: RepoWorld): Promise<Record<string, string>> {
  const sources: Record<string, string> = {};
  for (const skill of ["raycast", "pr-raycast", "zeta-old"]) {
    const dir = join(world.root, "sources", skill);
    await writeFiles(dir, { "SKILL.md": `# ${skill}\n` });
    sources[skill] = dir;
  }
  return sources;
}

/**
 * Update every installed plugin in `cwd` from local sources.
 */
export async function updateIn(
  world: RepoWorld,
  sourceSkills: Record<string, string> = world.sources,
  cwd = world.repo,
): Promise<{ pruned: string[]; updated: string[] }> {
  return updateSkills(
    { agents: [], global: false, project: true, skills: [], yes: true },
    {
      lockEnvironment: { cwd, home: world.home },
      now: () => new Date("2026-12-15T01:00:00.000Z"),
      sourceRoot: null,
      sourceSkills,
      warn: () => {},
    },
  );
}

/**
 * Make every recorded plugin look older, so update refreshes it.
 */
export async function ageReceipt(world: RepoWorld, cwd = world.repo): Promise<void> {
  const { dir } = await scopeStateDir("project", { cwd, home: world.home });
  const path = join(dir, "receipt.json");
  const receipt = JSON.parse(await readFile(path, "utf8"));
  for (const entry of Object.values(receipt.plugins) as Array<{ version: string }>) {
    entry.version = "0.0.0-old";
  }
  await writeFile(path, `${JSON.stringify(receipt, null, 2)}\n`);
}

/**
 * Remove every installed plugin from `cwd` (default: the repository root).
 */
export async function removeFrom(
  world: RepoWorld,
  cwd = world.repo,
  plugins: string[] = [],
  journal?: JournalHooks,
): Promise<string[]> {
  return removeSkills(
    { agents: [], global: false, project: true, skills: plugins, yes: true },
    {
      ...(journal ? { journal } : {}),
      lockEnvironment: { cwd, home: world.home },
      warn: () => {},
    },
  );
}

/**
 * Untracked and changed paths git reports (hidden paths are not listed).
 */
export async function gitStatus(cwd: string): Promise<string[]> {
  const out = await git(cwd, "status", "--porcelain", "--untracked-files=all");
  return out.split("\n").filter((line) => line !== "");
}

/**
 * Bytes of a file, or null when it is absent.
 */
export async function readOrNull(path: string): Promise<string | null> {
  try {
    return await readFile(path, "utf8");
  } catch {
    return null;
  }
}
