// Regression tests for the #699 review: removal safety, tracked-file policy
// on every mutation, skill collisions and aliases, shared stores, worktrees,
// effective ignores, dry-run parity and profile persistence.
import { describe, expect, test } from "bun:test";
import {
  lstat,
  mkdir,
  readFile,
  rename,
  rmdir,
  symlink,
  unlink,
  writeFile,
} from "node:fs/promises";
import { join } from "node:path";

import { planOps } from "../lib/adapters/execute.ts";
import { removeStalePluginSkills } from "../lib/gateway-commands.ts";
import { hashFile } from "../lib/lockfile.ts";
import type { AdapterPlan, RepoContext } from "../lib/adapters/types.ts";
import { readReceipt } from "../lib/journal/receipts.ts";
import { readExcludeBlock } from "../lib/modes/git-exclude.ts";
import { aliasKey, aliasOwner } from "../lib/modes/plan.ts";
import { readRepoContext, trackedAtOrUnder } from "../lib/modes/repo.ts";
import { readProfileModes } from "../lib/profile.ts";
import {
  createRepoWorld,
  dropRepoWorld,
  git,
  gitStatus,
  installInto,
  readOrNull,
  removeFrom,
  writeFiles,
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

const receiptOf = (world: RepoWorld, cwd = world.repo) =>
  readReceipt("project", { cwd, home: world.home });

describe("removal never leaves the project or ignores repository policy", () => {
  test("a store directory swapped for a symlink to outside content is kept", async () => {
    await withWorld({}, async (world) => {
      await installInto(world);
      const store = join(world.repo, ".agents/skills/zeta-alpha");
      const outside = join(world.root, "outside-zeta-alpha");
      await rename(store, outside);
      await symlink(outside, store);
      await removeFrom(world);
      expect(await readOrNull(join(outside, "SKILL.md"))).toBe("# zeta-alpha\n");
    });
  });

  test("force-added generated files are not deleted by an excluded removal", async () => {
    await withWorld({}, async (world) => {
      await installInto(world);
      await git(
        world.repo,
        "add",
        "-f",
        ".agents/skills/zeta-alpha/SKILL.md",
        ".codex/skills/zeta-alpha",
      );
      await expect(removeFrom(world)).rejects.toThrow("policy-blocked");
      const status = await gitStatus(world.repo);
      expect(status).toContain("A  .agents/skills/zeta-alpha/SKILL.md");
      expect(status).toContain("A  .codex/skills/zeta-alpha");
    });
  });

  test("path containment compares whole components (`..demo` is inside)", () => {
    const repo: RepoContext = {
      collisions: [],
      excludePath: "/r/.git/info/exclude",
      output: "excluded",
      top: "/r",
      tracked: new Set(["..demo/AGENTS.md", "x/y"]),
      worktrees: ["/r"],
    };
    expect(trackedAtOrUnder(repo, "/r/..demo")).toEqual(["..demo/AGENTS.md"]);
    expect(trackedAtOrUnder(repo, "/elsewhere/x/y")).toEqual([]);
  });

  test("git failures inside a repository are errors, not 'no repository'", async () => {
    await withWorld({}, async (world) => {
      const broken = async () => {
        throw new Error("fatal: detected dubious ownership");
      };
      await expect(readRepoContext(world.repo, broken)).rejects.toThrow("dubious ownership");
      let called = false;
      const outside = join(world.root, "plain");
      await mkdir(outside);
      // `world.root` has no `.git`, but a parent might: only assert git is
      // consulted when one exists and never when it cannot be.
      const context = await readRepoContext(outside, async (args, cwd) => {
        called = true;
        return git(cwd, ...args);
      });
      expect(context === null).toBe(!called);
    });
  });
});

describe("skill installs honor ownership, collision answers and aliases", () => {
  test("unowned store content is never overwritten; identical content is reused unclaimed", async () => {
    await withWorld({}, async (world) => {
      const store = join(world.repo, ".agents/skills/zeta-alpha");
      await writeFiles(store, { "SKILL.md": "# my local notes\n" });
      await expect(installInto(world)).rejects.toThrow("Destination collision");
      expect(await readOrNull(join(store, "SKILL.md"))).toBe("# my local notes\n");

      await writeFiles(store, {
        "SKILL.md": "# zeta-alpha\n",
        "docs/guide.md": "zeta-alpha guide\n",
      });
      await installInto(world);
      const receipt = await receiptOf(world);
      expect(Object.keys(receipt!.paths).filter((path) => path.startsWith(`${store}/`))).toEqual(
        [],
      );
    });
  });

  test("a qualified rename answer renames the destination and is recorded as an alias", async () => {
    const answers =
      "overrides:\n  collisions:\n    - capability: lgtm-hq/zeta-alpha:skill/zeta-alpha\n" +
      "      action: rename\n      name: zeta-alpha-ours\n";
    await withWorld({ "ai-skills.yaml": answers }, async (world) => {
      await writeFiles(world.repo, { ".codex/skills/zeta-alpha/SKILL.md": "# local\n" });
      await installInto(world);
      expect(await readOrNull(join(world.repo, ".codex/skills/zeta-alpha-ours/SKILL.md"))).toBe(
        "# zeta-alpha\n",
      );
      expect(await readOrNull(join(world.repo, ".codex/skills/zeta-alpha/SKILL.md"))).toBe(
        "# local\n",
      );
      const receipt = await receiptOf(world);
      expect(receipt!.aliases[aliasKey("zeta-alpha", "codex", "skill", "zeta-alpha")]).toBe(
        "zeta-alpha-ours",
      );
      // The alias covers the capability: a second install changes nothing.
      const before = await receiptOf(world);
      await installInto(world);
      expect((await receiptOf(world))!.generation).toBe(before!.generation);
      await removeFrom(world);
      expect(
        await readOrNull(join(world.repo, ".codex/skills/zeta-alpha-ours/SKILL.md")),
      ).toBeNull();
      expect(await readOrNull(join(world.repo, ".codex/skills/zeta-alpha/SKILL.md"))).toBe(
        "# local\n",
      );
    });
  });

  test("a keep answer leaves local content in place and installs the rest", async () => {
    const answers = "overrides:\n  collisions:\n    - capability: zeta-alpha\n      action: keep\n";
    await withWorld({ "ai-skills.yaml": answers }, async (world) => {
      await writeFiles(world.repo, { ".codex/skills/zeta-alpha/SKILL.md": "# local\n" });
      await installInto(world, { agents: ["codex"] });
      expect(await readOrNull(join(world.repo, ".codex/skills/zeta-alpha/SKILL.md"))).toBe(
        "# local\n",
      );
      expect(await readOrNull(join(world.repo, ".codex/skills/zeta-beta/SKILL.md"))).toBe(
        "# zeta-beta\n",
      );
    });
  });

  test("two skills resolving to one destination are refused, not merged", async () => {
    const answers =
      "overrides:\n  collisions:\n    - capability: zeta-alpha\n      action: rename\n" +
      "      name: zeta-beta\n";
    await withWorld({ "ai-skills.yaml": answers }, async (world) => {
      await expect(installInto(world)).rejects.toThrow(
        "zeta-alpha and zeta-beta both resolve to destination zeta-beta",
      );
      expect(await gitStatus(world.repo)).toEqual([]);
    });
  });

  test("a retired skill is removed from its renamed destination", async () => {
    await withWorld({}, async (world) => {
      const root = join(world.repo, ".cursor/skills");
      await writeFiles(root, { "zeta-ours/SKILL.md": "# zeta\n", "keep/SKILL.md": "# keep\n" });
      const entry = {
        agents: {
          cursor: {
            files: {
              "keep/SKILL.md": await hashFile(join(root, "keep/SKILL.md")),
              "zeta-ours/SKILL.md": await hashFile(join(root, "zeta-ours/SKILL.md")),
            },
            projector: "explode" as const,
            root,
          },
        },
        installedAt: "2026-12-15T00:00:00.000Z",
        projector: "explode" as const,
        repo: "lgtm-hq/ai-skills",
        sha: "v0.0.0-dev",
        skills: ["keep", "zeta"],
        vendor: "lgtm-hq",
        version: "0.0.0-dev",
      };
      await removeStalePluginSkills("pkg", entry, ["keep"], {
        destinationOf: (_agent, skill) => (skill === "zeta" ? "zeta-ours" : skill),
        hash: hashFile,
        removeDir: rmdir,
        removeFile: unlink,
        warn: () => {},
      });
      expect(await readOrNull(join(root, "zeta-ours/SKILL.md"))).toBeNull();
      expect(await readOrNull(join(root, "keep/SKILL.md"))).toBe("# keep\n");
    });
  });

  test("alias keys keep slash-containing package IDs intact", () => {
    expect(aliasOwner(aliasKey("org/package", "codex", "skill", "x"))).toBe("org/package");
  });
});

describe("shared stores and shared exclude files", () => {
  test("a store shared by two plugins survives the first removal and goes with the last", async () => {
    await withWorld({}, async (world) => {
      const exclude = join(world.repo, ".git/info/exclude");
      const original = await readOrNull(exclude);
      await installInto(world, { agents: ["codex"] });
      await installInto(world, { agents: ["cursor"], skills: ["zeta-beta"] });
      await removeFrom(world, world.repo, ["zeta-alpha"]);
      expect(await readFile(join(world.repo, ".cursor/skills/zeta-beta/SKILL.md"), "utf8")).toBe(
        "# zeta-beta\n",
      );
      const receipt = await receiptOf(world);
      const store = join(world.repo, ".agents/skills/zeta-beta/SKILL.md");
      expect(receipt!.paths[store]?.owner).toBe("zeta-beta");
      expect(await gitStatus(world.repo)).toEqual([]);
      await removeFrom(world, world.repo, ["zeta-beta"]);
      expect(await readOrNull(store)).toBeNull();
      expect(await readOrNull(exclude)).toBe(original ?? "");
    });
  });

  test("a store file edited while the removal runs is kept", async () => {
    await withWorld({}, async (world) => {
      await installInto(world, { agents: ["codex"] });
      const store = join(world.repo, ".agents/skills/zeta-alpha/SKILL.md");
      let edited = false;
      await removeFrom(world, world.repo, [], {
        afterOp: async () => {
          if (!edited) {
            edited = true;
            await writeFile(store, "# my edit\n");
          }
        },
      });
      expect(await readOrNull(store)).toBe("# my edit\n");
      expect(await readOrNull(join(world.repo, ".agents/skills/zeta-beta/SKILL.md"))).toBeNull();
    });
  });

  test("removing in one worktree keeps the patterns another worktree still needs", async () => {
    await withWorld({}, async (world) => {
      const tree = join(world.root, "tree");
      await git(world.repo, "worktree", "add", "-q", tree, "-b", "side");
      await installInto(world);
      await installInto(world, { cwd: tree });
      await removeFrom(world, tree);
      expect(await gitStatus(world.repo)).toEqual([]);
      expect(await gitStatus(tree)).toEqual([]);
      await removeFrom(world);
      expect(
        readExcludeBlock((await readOrNull(join(world.repo, ".git/info/exclude")))!),
      ).toBeNull();
    });
  });

  test("an ignore rule that re-includes generated output fails the install and rolls it back", async () => {
    await withWorld({ ".gitignore": "!/.codex/skills/zeta-alpha\n" }, async (world) => {
      const exclude = join(world.repo, ".git/info/exclude");
      const original = await readOrNull(exclude);
      await expect(installInto(world)).rejects.toThrow("visible to git");
      expect(await readOrNull(exclude)).toBe(original);
      expect(await gitStatus(world.repo)).toEqual([]);
    });
  });

  test("a concurrent edit to the exclude file is never overwritten", async () => {
    await withWorld({}, async (world) => {
      const exclude = join(world.repo, ".git/info/exclude");
      let index = -1;
      await installInto(world, {
        inspect: (plans) => {
          index = planOps(plans).findIndex(
            ({ op }) => op.kind === "write-file" && op.shared === true && op.path === exclude,
          );
        },
      });
      // The user edits the file after planning, while earlier ops are applied.
      const edit = async () => {
        await writeFile(exclude, `${(await readOrNull(exclude)) ?? ""}my-pattern\n`);
      };
      expect(index).toBeGreaterThan(0);
      await expect(
        installInto(world, {
          journal: {
            afterOp: async (at) => {
              if (at === index - 1) {
                await edit();
              }
            },
          },
        }),
      ).rejects.toThrow("changed after it was planned");
      expect(await readOrNull(exclude)).toEndWith("my-pattern\n");
      expect(await gitStatus(world.repo)).toEqual([]);
    });
  });
});

describe("dry runs and profile persistence match the install", () => {
  test("a dry run plans with the receipt's ownership, as the install does", async () => {
    const policy = { "ai-skills.yaml": "policy:\n  repoMaterialize: committed\n" };
    await withWorld(policy, async (world) => {
      await installInto(world, { agents: ["codex"] });
      await git(world.repo, "add", "-A");
      const skill = join(world.repo, ".codex/skills/zeta-alpha/SKILL.md");
      await writeFile(skill, "# edited\n");
      const plans: AdapterPlan[] = [];
      await installInto(world, {
        agents: ["codex"],
        inspect: (composed) => plans.push(...composed),
      });
      expect(plans.flatMap((plan) => plan.ops).some((op) => op.kind === "remove-owned")).toBe(true);
      await installInto(world, { agents: ["codex"] });
      expect(await readOrNull(skill)).toBe("# zeta-alpha\n");
    });
  });

  test("an explicit mode is recorded for hosts that were already installed", async () => {
    await withWorld({}, async (world) => {
      await installInto(world, { mode: null });
      expect(await readProfileModes(world.profile)).toEqual({});
      await installInto(world);
      expect(await readProfileModes(world.profile)).toEqual({
        codex: "repo-materialize",
        cursor: "repo-materialize",
      });
      expect((await lstat(world.profile)).isFile()).toBe(true);
    });
  });
});
