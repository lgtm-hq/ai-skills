import { describe, expect, test } from "bun:test";
import { lstat, mkdtemp, readdir, realpath, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { readReceipt } from "../lib/journal/receipts.ts";
import { EXCLUDE_START, readExcludeBlock } from "../lib/modes/git-exclude.ts";
import { readRepoContext, readRepoPolicy } from "../lib/modes/repo.ts";
import { readProfileModes } from "../lib/profile.ts";
import {
  createRepoWorld,
  dropRepoWorld,
  git,
  gitStatus,
  initRepo,
  installInto,
  readOrNull,
  removeFrom,
  REPO_SKILLS,
} from "./fixtures/repo-world.ts";
import type { RepoWorld } from "./fixtures/repo-world.ts";

async function withWorld<T>(
  tracked: Record<string, string>,
  run: (world: RepoWorld) => Promise<T>,
): Promise<T> {
  const world = await createRepoWorld(tracked);
  try {
    return await run(world);
  } finally {
    await dropRepoWorld(world);
  }
}

const DELIVERED = [
  "/.agents/skills/zeta-alpha/",
  "/.agents/skills/zeta-beta/",
  "/.codex/skills/zeta-alpha",
  "/.codex/skills/zeta-beta",
  "/.cursor/skills/zeta-alpha",
  "/.cursor/skills/zeta-beta",
];

describe("repository context", () => {
  test("is null outside a git work tree", async () => {
    const dir = await realpath(await mkdtemp(join(tmpdir(), "ai-skills-norepo-")));
    try {
      expect(await readRepoContext(dir)).toBeNull();
    } finally {
      await rm(dir, { force: true, recursive: true });
    }
  });

  test("reads the work tree, its exclude file and tracked paths from a subdirectory", async () => {
    await withWorld({ "docs/AGENTS.md": "# hand-written\n" }, async (world) => {
      const sub = join(world.repo, "docs");
      const repo = await readRepoContext(sub);
      expect(repo?.top).toBe(world.repo);
      expect(repo?.excludePath).toBe(join(world.repo, ".git", "info", "exclude"));
      expect([...repo!.tracked].sort()).toEqual(["README.md", "docs/AGENTS.md"]);
      expect(repo?.output).toBe("excluded");
    });
  });

  test("a linked worktree uses the shared exclude file and its own tracked paths", async () => {
    await withWorld({}, async (world) => {
      const tree = join(world.root, "tree");
      await git(world.repo, "worktree", "add", "-q", tree, "-b", "side");
      const repo = await readRepoContext(tree);
      expect(repo?.top).toBe(tree);
      expect(await realpath(repo!.excludePath).catch(() => repo!.excludePath)).toBe(
        join(world.repo, ".git", "info", "exclude"),
      );
      expect([...repo!.tracked]).toEqual(["README.md"]);
    });
  });

  test("a submodule checkout uses its own module exclude file", async () => {
    await withWorld({}, async (world) => {
      const upstream = join(world.root, "upstream");
      await initRepo(upstream, { "LIB.md": "lib\n" });
      await git(world.repo, "submodule", "add", "-q", upstream, "lib");
      const repo = await readRepoContext(join(world.repo, "lib"));
      expect(repo?.top).toBe(join(world.repo, "lib"));
      expect(repo?.excludePath).toBe(join(world.repo, ".git", "modules", "lib", "info", "exclude"));
      expect([...repo!.tracked]).toEqual(["LIB.md"]);
    });
  });

  test("reads policy.repoMaterialize and collision answers from the repository's ai-skills.yaml", async () => {
    await withWorld(
      {
        "ai-skills.yaml":
          "apiVersion: ai-skills.dev/v1\npolicy:\n  repoMaterialize: committed\n" +
          "overrides:\n  collisions:\n    - capability: zeta\n      action: rename\n      name: zeta-local\n" +
          "  projection:\n    - capability: acme/tools:workflow/ship\n      field: invocation\n",
      },
      async (world) => {
        expect(await readRepoPolicy(world.repo)).toEqual({
          collisions: [{ action: "rename", capability: "zeta", name: "zeta-local" }],
          output: "committed",
          projection: [{ capability: "acme/tools:workflow/ship", field: "invocation" }],
        });
        await writeFile(join(world.repo, "ai-skills.yaml"), "policy:\n  repoMaterialize: shared\n");
        await expect(readRepoPolicy(world.repo)).rejects.toThrow("must be excluded or committed");
        await writeFile(
          join(world.repo, "ai-skills.yaml"),
          "overrides:\n  projection:\n    - capability: ship\n      field: everything\n",
        );
        await expect(readRepoPolicy(world.repo)).rejects.toThrow(
          "needs exactly a fully qualified capability",
        );
        await writeFile(join(world.repo, "ai-skills.yaml"), "overrides:\n  projection: ship\n");
        await expect(readRepoPolicy(world.repo)).rejects.toThrow("must be a list");
      },
    );
  });

  test("an acceptance is exact: loose IDs and unknown keys are refused, x- keys allowed", async () => {
    await withWorld({}, async (world) => {
      const write = (entry: string) =>
        writeFile(
          join(world.repo, "ai-skills.yaml"),
          `overrides:\n  projection:\n    - ${entry}\n`,
        );
      for (const entry of [
        "{capability: ship, field: permissions}",
        "{capability: 'tools:workflow/ship', field: permissions}",
        "{capability: acme/tools, field: permissions}",
        "{capability: 'acme/tools:resource/ship', field: permissions}",
        "{capability: 'acme/tools:workflow/*', field: permissions}",
      ]) {
        await write(entry);
        await expect(readRepoPolicy(world.repo)).rejects.toThrow(
          "needs exactly a fully qualified capability",
        );
      }
      await write("{capability: 'acme/tools:workflow/ship', field: permissions, host: codex}");
      await expect(readRepoPolicy(world.repo)).rejects.toThrow("unexpected host");
      await write("{capability: 'acme/tools:workflow/ship', field: permissions, x-why: reviewed}");
      expect((await readRepoPolicy(world.repo)).projection).toEqual([
        { capability: "acme/tools:workflow/ship", field: "permissions" },
      ]);
    });
  });

  test("a symlinked ai-skills.yaml is never read as the repository's answers", async () => {
    await withWorld({}, async (world) => {
      const outside = join(world.root, "elsewhere.yaml");
      await writeFile(
        outside,
        "overrides:\n  projection:\n    - capability: acme/tools:workflow/ship\n      field: permissions\n",
      );
      await symlink(outside, join(world.repo, "ai-skills.yaml"));
      await expect(readRepoPolicy(world.repo)).rejects.toThrow("must be a regular file");
      await expect(readRepoContext(world.repo)).rejects.toThrow("must be a regular file");
    });
  });
});

describe("excluded repo-materialize", () => {
  test("creates only untracked paths, hides them in one managed block, and removal restores the file", async () => {
    await withWorld({}, async (world) => {
      const exclude = join(world.repo, ".git", "info", "exclude");
      const original = await readOrNull(exclude);
      await installInto(world);
      const text = (await readOrNull(exclude))!;
      expect(text.startsWith(original ?? "")).toBe(true);
      expect(readExcludeBlock(text)?.entries).toEqual(DELIVERED);
      expect(text.split(EXCLUDE_START).length).toBe(2);
      // Nothing delivered shows up for `git add -A`.
      expect(await gitStatus(world.repo)).toEqual([]);
      expect((await readdir(join(world.repo, ".codex", "skills"))).sort()).toEqual(REPO_SKILLS);

      // Every plan and receipt records mode and scope; the exclude file is never owned.
      const receipt = await readReceipt("project", { cwd: world.repo, home: world.home });
      for (const agent of ["codex", "cursor"]) {
        expect(receipt!.plugins["zeta-alpha"]!.agents[agent]).toMatchObject({
          mode: "repo-materialize",
          scope: "project",
        });
      }
      expect(Object.keys(receipt!.paths)).not.toContain(exclude);
      // The explicit mode is remembered per host in the consumer profile.
      expect(await readProfileModes(world.profile)).toEqual({
        codex: "repo-materialize",
        cursor: "repo-materialize",
      });

      // Reinstalling changes nothing (idempotent block).
      await installInto(world);
      expect(await readOrNull(exclude)).toBe(text);

      await removeFrom(world);
      expect(await readOrNull(exclude)).toBe(original ?? "");
      expect(await gitStatus(world.repo)).toEqual([]);
    });
  });

  test("keeps user lines around the block byte for byte", async () => {
    await withWorld({}, async (world) => {
      const exclude = join(world.repo, ".git", "info", "exclude");
      await writeFile(exclude, "# mine\n*.scratch\n");
      await installInto(world);
      await writeFile(exclude, `${await readOrNull(exclude)}after-block\n`);
      await removeFrom(world);
      expect(await readOrNull(exclude)).toBe("# mine\n*.scratch\nafter-block\n");
    });
  });

  test("delivers into a linked worktree through the shared exclude file", async () => {
    await withWorld({}, async (world) => {
      const tree = join(world.root, "tree");
      await git(world.repo, "worktree", "add", "-q", tree, "-b", "side");
      await installInto(world, { cwd: tree });
      expect(await gitStatus(tree)).toEqual([]);
      const shared = await readOrNull(join(world.repo, ".git", "info", "exclude"));
      expect(readExcludeBlock(shared!)?.entries).toEqual(DELIVERED);
      await removeFrom(world, tree);
      expect(
        readExcludeBlock((await readOrNull(join(world.repo, ".git", "info", "exclude")))!),
      ).toBeNull();
    });
  });

  test("delivers into a submodule checkout through its module exclude file", async () => {
    await withWorld({}, async (world) => {
      const upstream = join(world.root, "upstream");
      await initRepo(upstream, { "LIB.md": "lib\n" });
      await git(world.repo, "submodule", "add", "-q", upstream, "lib");
      await git(world.repo, "commit", "-q", "-m", "add lib");
      const lib = join(world.repo, "lib");
      await installInto(world, { cwd: lib });
      expect(await gitStatus(lib)).toEqual([]);
      const moduleExclude = join(world.repo, ".git", "modules", "lib", "info", "exclude");
      expect(readExcludeBlock((await readOrNull(moduleExclude))!)?.entries).toEqual(DELIVERED);
      // The superproject's own exclude file is untouched.
      const superExclude = await readOrNull(join(world.repo, ".git", "info", "exclude"));
      expect(superExclude === null || readExcludeBlock(superExclude) === null).toBe(true);
      await removeFrom(world, lib);
      expect(readExcludeBlock((await readOrNull(moduleExclude))!)).toBeNull();
    });
  });

  test("refuses to replace a tracked path and writes nothing", async () => {
    await withWorld({ ".agents/skills/zeta-alpha/SKILL.md": "# team copy\n" }, async (world) => {
      const exclude = join(world.repo, ".git", "info", "exclude");
      const original = await readOrNull(exclude);
      await expect(installInto(world)).rejects.toThrow(
        "policy-blocked: excluded repo-materialize never modifies tracked files",
      );
      expect(await readOrNull(exclude)).toBe(original);
      expect(await readOrNull(join(world.repo, ".agents/skills/zeta-alpha/SKILL.md"))).toBe(
        "# team copy\n",
      );
      expect(await gitStatus(world.repo)).toEqual([]);
    });
  });

  test("an explicit mode that does not fit the scope is rejected, never rerouted", async () => {
    await withWorld({}, async (world) => {
      await expect(installInto(world, { mode: "user-explode" })).rejects.toThrow(
        "project scope uses repo-materialize",
      );
      expect(await gitStatus(world.repo)).toEqual([]);
    });
  });

  test("project-scope explode without --mode is repo-materialize too", async () => {
    await withWorld({}, async (world) => {
      await installInto(world, { mode: null });
      expect(await gitStatus(world.repo)).toEqual([]);
      expect(await readProfileModes(world.profile)).toEqual({});
    });
  });
});

describe("committed repo-materialize", () => {
  test("applies only when the repository's ai-skills.yaml opts in", async () => {
    const policy = { "ai-skills.yaml": "policy:\n  repoMaterialize: committed\n" };
    await withWorld(policy, async (world) => {
      const exclude = join(world.repo, ".git", "info", "exclude");
      const original = await readOrNull(exclude);
      await installInto(world);
      // Committed output is not hidden: git sees the delivered files.
      expect(await readOrNull(exclude)).toBe(original);
      const status = await gitStatus(world.repo);
      expect(status).toContain("?? .codex/skills/zeta-alpha/SKILL.md");
      // Copies, not links into this checkout: a clone elsewhere works.
      expect((await lstat(join(world.repo, ".codex/skills/zeta-alpha"))).isDirectory()).toBe(true);
      expect(status.some((line) => line.startsWith("?? .agents/"))).toBe(false);
      await git(world.repo, "add", "-A");
      await git(world.repo, "commit", "-q", "-m", "delivered");
      const clone = join(world.root, "clone");
      await git(world.root, "clone", "-q", world.repo, clone);
      expect(await readOrNull(join(clone, ".cursor/skills/zeta-beta/SKILL.md"))).toBe(
        "# zeta-beta\n",
      );
    });
  });
});
