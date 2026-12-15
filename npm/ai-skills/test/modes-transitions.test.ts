// Regression tests for the #699 round 2 review: symlinked project
// directories, receipt-only ownership on update, update visibility checks,
// the excluded-to-committed policy switch and retired renamed skills.
import { describe, expect, test } from "bun:test";
import { spawn } from "node:child_process";
import { lstat, mkdir, readFile, rename, symlink, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";

import { assertRealDirectories } from "../lib/journal/journal.ts";
import { readReceipt, scopeStateDir } from "../lib/journal/receipts.ts";
import {
  blockHash,
  markerBody,
  markerConfigKey,
  upsertMarkerBlock,
} from "../lib/modes/marker-block.ts";
import { recoverState } from "../lib/journal/recover.ts";
import { rollbackGeneration } from "../lib/journal/rollback.ts";
import { PACKAGE_ROOT } from "../lib/paths.ts";
import { readExcludeBlock } from "../lib/modes/git-exclude.ts";
import { aliasKey } from "../lib/modes/plan.ts";
import { readRepoContext } from "../lib/modes/repo.ts";
import {
  ageReceipt,
  createRepoWorld,
  dropRepoWorld,
  git,
  gitStatus,
  initRepo,
  installInto,
  raycastSources,
  readOrNull,
  removeFrom,
  updateIn,
  writeFiles,
} from "./fixtures/repo-world.ts";
import type { RepoWorld } from "./fixtures/repo-world.ts";

const COMMITTED = { "ai-skills.yaml": "policy:\n  repoMaterialize: committed\n" };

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

const excludeOf = async (world: RepoWorld) =>
  readExcludeBlock((await readOrNull(join(world.repo, ".git/info/exclude"))) ?? "")?.entries ?? [];

describe("project output never leaves the project through a symlink", () => {
  test("a store parent swapped for a symlink keeps the outside copy on remove", async () => {
    await withWorld({}, async (world) => {
      await installInto(world, { agents: ["codex"] });
      const outside = join(world.root, "outside-agents");
      await rename(join(world.repo, ".agents"), outside);
      await symlink(outside, join(world.repo, ".agents"));
      await removeFrom(world);
      expect(await readOrNull(join(outside, "skills/zeta-alpha/SKILL.md"))).toBe("# zeta-alpha\n");
    });
  });

  test("a fresh install refuses a store parent that is a symlink", async () => {
    await withWorld({}, async (world) => {
      const outside = join(world.root, "outside-agents");
      await mkdir(outside);
      await symlink(outside, join(world.repo, ".agents"));
      await expect(installInto(world, { agents: ["codex"] })).rejects.toThrow(
        "symlinked directory",
      );
      expect(await readOrNull(join(outside, "skills/zeta-alpha/SKILL.md"))).toBeNull();
    });
  });

  test("a host root swapped for a symlink is refused by remove and update", async () => {
    await withWorld(COMMITTED, async (world) => {
      await installInto(world, { agents: ["codex"] });
      const outside = join(world.root, "outside-codex-skills");
      await rename(join(world.repo, ".codex/skills"), outside);
      await symlink(outside, join(world.repo, ".codex/skills"));
      await expect(removeFrom(world)).rejects.toThrow("symlinked directory");
      await writeFile(join(outside, "zeta-alpha/SKILL.md"), "# drifted\n");
      await expect(updateIn(world)).rejects.toThrow("symlinked directory");
      expect(await readOrNull(join(outside, "zeta-alpha/SKILL.md"))).toBe("# drifted\n");
      expect(await readOrNull(join(outside, "zeta-beta/SKILL.md"))).toBe("# zeta-beta\n");
    });
  });
});

describe("the project directory itself", () => {
  test("the journal refuses ops when the project directory became a symlink", async () => {
    await withWorld({}, async (world) => {
      const target = join(world.repo, ".agents/skills/x/SKILL.md");
      await assertRealDirectories(world.repo, dirname(target), "write-file");
      const moved = join(world.root, "moved-repo");
      await rename(world.repo, moved);
      await symlink(moved, world.repo);
      // Swapped after planning: every path below the base would resolve elsewhere.
      await expect(
        assertRealDirectories(world.repo, dirname(target), "write-file"),
      ).rejects.toThrow(`symlinked directory: ${world.repo}`);
    });
  });
});

describe("undo never leaves the project through a symlink", () => {
  test("rollback keeps a file behind a store parent swapped for a symlink", async () => {
    await withWorld({}, async (world) => {
      await installInto(world, { agents: ["codex"] });
      const outside = join(world.root, "outside-agents");
      await rename(join(world.repo, ".agents"), outside);
      await symlink(outside, join(world.repo, ".agents"));
      await rollbackGeneration({
        env: { cwd: world.repo, home: world.home },
        report: () => {},
        scope: "project",
      }).catch(() => undefined);
      expect(await readOrNull(join(outside, "skills/zeta-alpha/SKILL.md"))).toBe("# zeta-alpha\n");
    });
  });

  test("crash recovery keeps a file behind a store parent swapped for a symlink", async () => {
    await withWorld({}, async (world) => {
      const result = await new Promise<NodeJS.Signals | null>((resolve, reject) => {
        const child = spawn(
          process.execPath,
          [join(PACKAGE_ROOT, "test/fixtures/repo-child.ts"), JSON.stringify(world), "after"],
          { env: { ...process.env, AI_SKILLS_NO_UPDATE_CHECK: "1" }, stdio: "ignore" },
        );
        child.on("error", reject);
        child.on("close", (_code, signal) => resolve(signal));
      });
      expect(result).toBe("SIGKILL");
      const outside = join(world.root, "outside-agents");
      await rename(join(world.repo, ".agents"), outside);
      await symlink(outside, join(world.repo, ".agents"));
      await recoverState({ cwd: world.repo, home: world.home }).catch(() => undefined);
      expect(await readOrNull(join(outside, "skills/zeta-alpha/SKILL.md"))).toBe("# zeta-alpha\n");
    });
  });
});

describe("updates replace only what the receipt owns", () => {
  test("a reused identical store stays unclaimed, so a later local edit is not overwritten", async () => {
    await withWorld({}, async (world) => {
      const store = join(world.repo, ".agents/skills/zeta-alpha");
      await writeFiles(store, {
        "SKILL.md": "# zeta-alpha\n",
        "docs/guide.md": "zeta-alpha guide\n",
      });
      await installInto(world, { agents: ["codex"] });
      await writeFile(join(store, "SKILL.md"), "# my local edit\n");
      await expect(updateIn(world)).rejects.toThrow("Destination collision");
      expect(await readOrNull(join(store, "SKILL.md"))).toBe("# my local edit\n");
    });
  });

  test("extra files next to installed ones stop a replacement (copies and store)", async () => {
    await withWorld(COMMITTED, async (world) => {
      await installInto(world, { agents: ["codex"] });
      const dest = join(world.repo, ".codex/skills/zeta-alpha");
      await writeFile(join(dest, "my-notes.md"), "mine\n");
      await writeFile(join(dest, "SKILL.md"), "# changed\n");
      await expect(updateIn(world)).rejects.toThrow("did not install");
      expect(await readOrNull(join(dest, "my-notes.md"))).toBe("mine\n");
    });
    await withWorld({}, async (world) => {
      await installInto(world, { agents: ["codex"] });
      const store = join(world.repo, ".agents/skills/zeta-alpha");
      await writeFile(join(store, "my-notes.md"), "mine\n");
      await writeFile(join(store, "SKILL.md"), "# changed\n");
      await expect(updateIn(world)).rejects.toThrow("did not install");
      expect(await readOrNull(join(store, "my-notes.md"))).toBe("mine\n");
    });
  });
});

describe("excluded updates are checked like installs", () => {
  test("an update adding output an ignore rule re-includes rolls back", async () => {
    await withWorld({ ".gitignore": "!/.codex/skills/pr-raycast\n" }, async (world) => {
      const sources = await raycastSources(world);
      await installInto(world, { agents: ["codex"], skills: ["raycast"], sources });
      const before = await readReceipt("project", { cwd: world.repo, home: world.home });
      await ageReceipt(world);
      await expect(updateIn(world, sources)).rejects.toThrow("visible to git");
      expect(await gitStatus(world.repo)).toEqual([]);
      const after = await readReceipt("project", { cwd: world.repo, home: world.home });
      expect(after!.generation).toBe(before!.generation);
    });
  });
});

describe("switching repoMaterialize from excluded to committed", () => {
  test("a reinstall turns links into committable copies and drops their exclusions", async () => {
    await withWorld({}, async (world) => {
      await installInto(world, { agents: ["codex"] });
      expect(await excludeOf(world)).toContain("/.codex/skills/zeta-alpha");
      await writeFile(join(world.repo, "ai-skills.yaml"), COMMITTED["ai-skills.yaml"]);
      await git(world.repo, "add", "ai-skills.yaml");
      await git(world.repo, "commit", "-q", "-m", "commit output");
      await installInto(world, { agents: ["codex"] });
      const dest = join(world.repo, ".codex/skills/zeta-alpha");
      expect((await lstat(dest)).isDirectory()).toBe(true);
      expect(await excludeOf(world)).not.toContain("/.codex/skills/zeta-alpha");
      expect(await gitStatus(world.repo)).toContain("?? .codex/skills/zeta-alpha/SKILL.md");
    });
  });

  test("hidden copies from an excluded --copy install become committable on reinstall", async () => {
    await withWorld({}, async (world) => {
      await installInto(world, { agents: ["codex"], copy: true });
      expect(await excludeOf(world)).toContain("/.codex/skills/zeta-alpha/");
      await writeFile(join(world.repo, "ai-skills.yaml"), COMMITTED["ai-skills.yaml"]);
      await git(world.repo, "add", "ai-skills.yaml");
      await git(world.repo, "commit", "-q", "-m", "commit output");
      await installInto(world, { agents: ["codex"], copy: true });
      expect(await excludeOf(world)).not.toContain("/.codex/skills/zeta-alpha/");
      expect(await gitStatus(world.repo)).toContain("?? .codex/skills/zeta-alpha/SKILL.md");
    });
  });

  test("hidden copies are not released while another worktree still has them", async () => {
    await withWorld({}, async (world) => {
      const tree = join(world.root, "tree");
      await git(world.repo, "worktree", "add", "-q", tree, "-b", "side");
      await installInto(world, { agents: ["codex"], copy: true });
      await installInto(world, { agents: ["codex"], copy: true, cwd: tree });
      await writeFile(join(world.repo, "ai-skills.yaml"), COMMITTED["ai-skills.yaml"]);
      await expect(installInto(world, { agents: ["codex"], copy: true })).rejects.toThrow(
        "Cannot switch",
      );
      expect(await gitStatus(tree)).toEqual([]);
    });
  });

  test("the switch is refused while another worktree still needs an exclusion", async () => {
    await withWorld({}, async (world) => {
      const tree = join(world.root, "tree");
      await git(world.repo, "worktree", "add", "-q", tree, "-b", "side");
      await installInto(world, { agents: ["codex"] });
      await installInto(world, { agents: ["codex"], cwd: tree });
      await writeFile(join(world.repo, "ai-skills.yaml"), COMMITTED["ai-skills.yaml"]);
      await expect(installInto(world, { agents: ["codex"] })).rejects.toThrow("Cannot switch");
      expect(await gitStatus(tree)).toEqual([]);
    });
  });
});

describe("retired renamed skills", () => {
  test("update releases the retired alias's store, its exclusions and its alias", async () => {
    const answers =
      "overrides:\n  collisions:\n    - capability: zeta-old\n      action: rename\n" +
      "      name: ours\n";
    await withWorld({ "ai-skills.yaml": answers }, async (world) => {
      const sources = await raycastSources(world);
      await installInto(world, {
        agents: ["codex"],
        skills: ["raycast", "pr-raycast", "zeta-old"],
        sources,
      });
      expect(await readOrNull(join(world.repo, ".agents/skills/ours/SKILL.md"))).toBe(
        "# zeta-old\n",
      );
      await ageReceipt(world);
      await updateIn(world, sources);
      expect(await readOrNull(join(world.repo, ".codex/skills/ours"))).toBeNull();
      expect(await readOrNull(join(world.repo, ".agents/skills/ours/SKILL.md"))).toBeNull();
      const entries = await excludeOf(world);
      expect(entries.some((entry) => entry.includes("/ours"))).toBe(false);
      const receipt = await readReceipt("project", { cwd: world.repo, home: world.home });
      expect(receipt!.aliases[aliasKey("raycast", "codex", "skill", "zeta-old")]).toBeUndefined();
      expect(await gitStatus(world.repo)).toEqual([]);
    });
  });
});

describe("stores shared across plugins during one update", () => {
  test("a store one plugin retires is kept for the link another plugin adds", async () => {
    await withWorld({}, async (world) => {
      const sources = await raycastSources(world);
      for (const skill of [
        "analyze-code",
        "analyze-project",
        "analyze-tests",
        "audit-merges",
        "sweep-prs",
      ]) {
        const dir = join(world.root, "sources", skill);
        await writeFiles(dir, { "SKILL.md": `# ${skill}\n` });
        sources[skill] = dir;
      }
      // `analysis` carries a skill its catalog no longer has; `raycast`
      // lacks one its catalog now adds, on another host.
      await installInto(world, {
        agents: ["codex"],
        bundle: "analysis",
        skills: ["analyze-code", "pr-raycast"],
        sources,
      });
      await installInto(world, {
        agents: ["cursor"],
        bundle: "raycast",
        skills: ["raycast"],
        sources,
      });
      await ageReceipt(world);
      await updateIn(world, sources);
      expect(await readOrNull(join(world.repo, ".codex/skills/pr-raycast"))).toBeNull();
      expect(await readOrNull(join(world.repo, ".cursor/skills/pr-raycast/SKILL.md"))).toBe(
        "# pr-raycast\n",
      );
      expect(await gitStatus(world.repo)).toEqual([]);
    });
  });
});

describe("stores whose last link the update replaces", () => {
  test("a retired store is released when the other consumer switches to copies", async () => {
    await withWorld({}, async (world) => {
      const sources = await raycastSources(world);
      for (const skill of [
        "analyze-code",
        "analyze-project",
        "analyze-tests",
        "audit-merges",
        "sweep-prs",
      ]) {
        const dir = join(world.root, "sources", skill);
        await writeFiles(dir, { "SKILL.md": `# ${skill}\n` });
        sources[skill] = dir;
      }
      await installInto(world, {
        agents: ["codex"],
        bundle: "analysis",
        skills: ["analyze-code", "pr-raycast"],
        sources,
      });
      await installInto(world, {
        agents: ["cursor"],
        bundle: "raycast",
        skills: ["raycast", "pr-raycast"],
        sources,
      });
      expect((await lstat(join(world.repo, ".cursor/skills/pr-raycast"))).isSymbolicLink()).toBe(
        true,
      );
      // Committed output: every remaining destination becomes a copy, and
      // `analysis` retires `pr-raycast`, so nothing links to its store any more.
      await writeFile(join(world.repo, "ai-skills.yaml"), COMMITTED["ai-skills.yaml"]);
      await git(world.repo, "add", "ai-skills.yaml");
      await git(world.repo, "commit", "-q", "-m", "commit output");
      await ageReceipt(world);
      await updateIn(world, sources);
      expect((await lstat(join(world.repo, ".cursor/skills/pr-raycast"))).isDirectory()).toBe(true);
      expect(await readOrNull(join(world.repo, ".cursor/skills/pr-raycast/SKILL.md"))).toBe(
        "# pr-raycast\n",
      );
      expect(await readOrNull(join(world.repo, ".agents/skills/pr-raycast/SKILL.md"))).toBeNull();
    });
  });
});

describe("marker blocks in tracked shared files", () => {
  /** Give the installed plugin a receipt-owned block in AGENTS.md, as a role delivering one would. */
  async function addBlock(world: RepoWorld): Promise<string> {
    const agents = join(world.repo, "AGENTS.md");
    const original = (await readOrNull(agents))!;
    await writeFile(agents, upsertMarkerBlock(original, "zeta-alpha", "Use lintro."));
    const { dir } = await scopeStateDir("project", { cwd: world.repo, home: world.home });
    const path = join(dir, "receipt.json");
    const receipt = JSON.parse(await readFile(path, "utf8"));
    receipt.configKeys[markerConfigKey(agents, "zeta-alpha")] = {
      hash: blockHash(markerBody("Use lintro.")),
      owner: "zeta-alpha",
    };
    await writeFile(path, `${JSON.stringify(receipt, null, 2)}\n`);
    return original;
  }

  test("committed output removes its block from a tracked file and keeps the bytes around it", async () => {
    const tracked = { ...COMMITTED, "AGENTS.md": "# Team agents\n\nHand-written.\n" };
    await withWorld(tracked, async (world) => {
      await installInto(world, { agents: ["codex"] });
      const original = await addBlock(world);
      await removeFrom(world);
      expect(await readOrNull(join(world.repo, "AGENTS.md"))).toBe(original);
      const receipt = await readReceipt("project", { cwd: world.repo, home: world.home });
      expect(receipt!.plugins["zeta-alpha"]).toBeUndefined();
    });
  });

  test("excluded output still refuses to edit a tracked shared file", async () => {
    await withWorld({ "AGENTS.md": "# Team agents\n" }, async (world) => {
      await installInto(world, { agents: ["codex"] });
      await addBlock(world);
      await expect(removeFrom(world)).rejects.toThrow("policy-blocked");
    });
  });
});

describe("repository paths and exclude bytes", () => {
  test("worktree paths that git would quote are read verbatim", async () => {
    await withWorld({}, async (world) => {
      const tree = join(world.root, "tree-é\tx");
      await git(world.repo, "worktree", "add", "-q", tree, "-b", "side");
      expect((await readRepoContext(world.repo))?.worktrees).toContain(tree);
    });
  });

  test("a repository whose path ends in a space is read correctly", async () => {
    await withWorld({}, async (world) => {
      const spaced = join(world.root, "space ");
      await initRepo(spaced, { "README.md": "x\n" });
      expect((await readRepoContext(spaced))?.top).toBe(spaced);
    });
  });

  test("an exclude file that is not UTF-8 keeps every byte", async () => {
    await withWorld({}, async (world) => {
      const exclude = join(world.repo, ".git/info/exclude");
      const original = Buffer.from([0xff, 0xfe, 0x0a, 0x23, 0x20, 0xe9, 0x0a]);
      await writeFile(exclude, original);
      await installInto(world, { agents: ["codex"] });
      expect(await excludeOf(world)).toContain("/.codex/skills/zeta-alpha");
      expect((await readFile(exclude)).subarray(0, original.length)).toEqual(original);
      await removeFrom(world);
      expect(await readFile(exclude)).toEqual(original);
    });
  });
});
