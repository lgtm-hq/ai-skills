import { describe, expect, test } from "bun:test";
import { mkdir, readdir, readFile, rename, rm, symlink, writeFile } from "node:fs/promises";
import { join } from "node:path";

import { applyPlan } from "../lib/adapters/execute.ts";
import { nodeReadOnlyFs } from "../lib/adapters/fs.ts";
import type { AdapterPlan, KeptItem, Mode, PlanInput, Role } from "../lib/adapters/types.ts";
import { PACKAGE_ROOT } from "../lib/paths.ts";
import {
  CollisionError,
  createProjectionRegistry,
  planProjectedFiles,
} from "../lib/modes/files.ts";
import type { RoleProjection } from "../lib/modes/files.ts";
import { readExcludeBlock } from "../lib/modes/git-exclude.ts";
import {
  blockHash,
  findMarkerBlock,
  markerConfigKey,
  MarkerBlockTamperedError,
} from "../lib/modes/marker-block.ts";
import { aliasKey } from "../lib/modes/plan.ts";
import { finalizeRepoPlans, PolicyBlockedError, readRepoContext } from "../lib/modes/repo.ts";
import {
  createRepoWorld,
  dropRepoWorld,
  gitStatus,
  readOrNull,
  writeFiles,
} from "./fixtures/repo-world.ts";
import type { RepoWorld } from "./fixtures/repo-world.ts";

/** A role the gateway does not know; the mode layer must not care. */
const DUMMY = "dummy-role" as Role;
const OWNER = "dummy-pkg";

function dummyProjection(shared: string | null = null): RoleProjection {
  return {
    destination: (_host, mode) => (mode === "user-explode" ? ".dummy/user" : ".dummy/repo"),
    role: DUMMY,
    sharedFile: () => shared,
  };
}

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

/** Dummy sources: one directory item and one single-file item. */
async function dummyItems(world: RepoWorld, names = ["thing", "note.md"]): Promise<KeptItem[]> {
  const items: KeptItem[] = [];
  for (const name of names) {
    const source = join(world.root, "dummy-src", name);
    if (name.endsWith(".md")) {
      await writeFiles(join(world.root, "dummy-src"), { [name]: `# ${name}\n` });
    } else {
      await writeFiles(source, { "MAIN.md": `# ${name}\n`, "nested/extra.txt": "extra\n" });
    }
    items.push({ id: name.replace(/\.md$/, ""), name, role: DUMMY, source });
  }
  return items;
}

async function input(
  world: RepoWorld,
  mode: Mode,
  items: KeptItem[],
  options: PlanInput["options"] = {},
): Promise<PlanInput> {
  return {
    env: { cwd: world.repo, home: world.home },
    fs: nodeReadOnlyFs,
    host: "codex",
    kept: { description: "", items, pluginId: OWNER, skills: [], version: "1" },
    mode,
    options: {
      ...(mode === "repo-materialize" ? { repo: await readRepoContext(world.repo) } : {}),
      ...options,
    },
    owned: [],
    role: DUMMY,
    scope: mode === "user-explode" ? "user" : "project",
  };
}

/** A complete plan around the mode layer's parts, finalized like an install. */
async function planDummy(projection: RoleProjection, planInput: PlanInput): Promise<AdapterPlan> {
  const parts = await planProjectedFiles(projection, planInput, planInput.kept.items ?? []);
  const plan: AdapterPlan = {
    adapter: "skill-explode",
    host: planInput.host,
    mode: planInput.mode,
    pluginId: OWNER,
    recovery: "reversible",
    role: DUMMY,
    scope: planInput.scope,
    support: {
      adapter: "skill-explode",
      deviations: [],
      host: planInput.host,
      lostFields: [],
      mode: planInput.mode,
      reason: null,
      role: DUMMY,
      route: "available",
      scope: planInput.scope,
      state: "unverified",
    },
    ...parts,
  };
  await finalizeRepoPlans([plan], nodeReadOnlyFs);
  return plan;
}

async function apply(world: RepoWorld, plan: AdapterPlan, failBeforeOp?: number) {
  return applyPlan(plan, {
    journalRoot: join(world.root, "journal"),
    ...(failBeforeOp === undefined ? {} : { failBeforeOp }),
  });
}

describe("role-agnostic file modes", () => {
  test("the mode layer names no role", async () => {
    const dir = join(PACKAGE_ROOT, "lib", "modes");
    for (const name of await readdir(dir)) {
      const text = (await readFile(join(dir, name), "utf8")).replaceAll("ai-skills", "");
      expect(text).not.toMatch(/\b(skills?|instructions?|specialists?|workflows?|lifecycle)\b/i);
      expect(text).not.toMatch(/\bintegrations?\b/i);
    }
  });

  test("a registered dummy role is delivered in user-explode and repo-materialize", async () => {
    await withWorld({}, async (world) => {
      const registry = createProjectionRegistry();
      const projection = registry.register(dummyProjection());
      expect(registry.get(DUMMY)).toBe(projection);
      expect(() => registry.register(dummyProjection())).toThrow("already registered");
      const items = await dummyItems(world);

      const user = await planDummy(projection, await input(world, "user-explode", items));
      expect(user.materialize).toBeUndefined();
      await (await apply(world, user)).commit();
      expect(await readOrNull(join(world.home, ".dummy/user/thing/nested/extra.txt"))).toBe(
        "extra\n",
      );
      expect(await readOrNull(join(world.home, ".dummy/user/note.md"))).toBe("# note.md\n");
      expect(Object.keys(user.owns!.files).sort()).toEqual([
        "note.md",
        "thing/MAIN.md",
        "thing/nested/extra.txt",
      ]);
      expect(user.aliases).toEqual({
        [aliasKey(OWNER, "codex", DUMMY, "note")]: "note.md",
        [aliasKey(OWNER, "codex", DUMMY, "thing")]: "thing",
      });

      const repo = await planDummy(projection, await input(world, "repo-materialize", items));
      expect(repo.materialize?.excludes).toEqual(["/.dummy/repo/note.md", "/.dummy/repo/thing/"]);
      await (await apply(world, repo)).commit();
      expect(await readOrNull(join(world.repo, ".dummy/repo/thing/MAIN.md"))).toBe("# thing\n");
      const exclude = await readOrNull(join(world.repo, ".git/info/exclude"));
      expect(readExcludeBlock(exclude!)?.entries).toEqual([
        "/.dummy/repo/note.md",
        "/.dummy/repo/thing/",
      ]);
      expect(await gitStatus(world.repo)).toEqual([]);
    });
  });

  test("rejects mode and scope pairs and hosts without a recorded route", async () => {
    await withWorld({}, async (world) => {
      const items = await dummyItems(world, ["thing"]);
      const wrongScope = {
        ...(await input(world, "user-explode", items)),
        scope: "project" as const,
      };
      await expect(planProjectedFiles(dummyProjection(), wrongScope, items)).rejects.toThrow(
        "project scope uses repo-materialize",
      );
      const unrouted: RoleProjection = { destination: () => null, role: DUMMY };
      await expect(
        planProjectedFiles(unrouted, await input(world, "user-explode", items), items),
      ).rejects.toThrow("no dummy-role route is recorded for codex in user-explode");
    });
  });
});

describe("destination collisions and aliases", () => {
  test("unowned content is rejected before any write; identical content is skipped unclaimed", async () => {
    await withWorld({}, async (world) => {
      const items = await dummyItems(world, ["thing"]);
      const dest = join(world.home, ".dummy/user/thing");
      await writeFiles(dest, { "MAIN.md": "# local edit\n" });
      await expect(
        planProjectedFiles(dummyProjection(), await input(world, "user-explode", items), items),
      ).rejects.toThrow(CollisionError);
      expect(await readOrNull(join(dest, "MAIN.md"))).toBe("# local edit\n");

      await rm(dest, { force: true, recursive: true });
      await writeFiles(dest, { "MAIN.md": "# thing\n", "nested/extra.txt": "extra\n" });
      const parts = await planProjectedFiles(
        dummyProjection(),
        await input(world, "user-explode", items),
        items,
      );
      expect(parts.ops).toEqual([]);
      expect(parts.owns?.files).toEqual({});
      expect(parts.aliases).toEqual({});
      expect(parts.notes[0]).toContain("skipped identical");
    });
  });

  test("overrides.collisions in the repository answer a collision without prompting", async () => {
    const policy = (action: string) =>
      `overrides:\n  collisions:\n    - capability: thing\n      action: ${action}\n` +
      (action === "rename" ? "      name: thing-ours\n" : "");
    await withWorld({}, async (world) => {
      const items = await dummyItems(world, ["thing"]);
      await writeFiles(world.repo, { ".dummy/repo/thing/MAIN.md": "# local\n" });
      await writeFile(join(world.repo, "ai-skills.yaml"), policy("rename"));
      const renamed = await planProjectedFiles(
        dummyProjection(),
        await input(world, "repo-materialize", items),
        items,
      );
      expect(renamed.aliases).toEqual({ [aliasKey(OWNER, "codex", DUMMY, "thing")]: "thing-ours" });
      await writeFile(join(world.repo, "ai-skills.yaml"), policy("keep"));
      const kept = await planProjectedFiles(
        dummyProjection(),
        await input(world, "repo-materialize", items),
        items,
      );
      expect(kept.ops).toEqual([]);
      expect(kept.notes[0]).toContain("keep");
    });
  });

  test("a recorded alias keeps the destination after the capability is renamed", async () => {
    await withWorld({}, async (world) => {
      const [item] = await dummyItems(world, ["thing"]);
      const first = await planDummy(dummyProjection(), await input(world, "user-explode", [item!]));
      await (await apply(world, first)).commit();
      const renamed = { ...item!, name: "thing-renamed" };
      const second = await planProjectedFiles(
        dummyProjection(),
        {
          ...(await input(world, "user-explode", [renamed], { aliases: first.aliases! })),
          owned: ["thing"],
        },
        [renamed],
      );
      expect(second.aliases).toEqual(first.aliases);
      expect(second.ops[0]).toMatchObject({
        kind: "remove-owned",
        path: join(world.home, ".dummy/user/thing"),
      });
      expect(second.ops.some((op) => op.kind !== "host-exec" && op.path.includes("renamed"))).toBe(
        false,
      );
    });
  });
});

describe("owned content and consent", () => {
  test("an owned destination edited since install is refused, not replaced", async () => {
    await withWorld({}, async (world) => {
      const [item] = await dummyItems(world, ["thing"]);
      const first = await planDummy(dummyProjection(), await input(world, "user-explode", [item!]));
      await (await apply(world, first)).commit();
      const recorded = Object.fromEntries(
        first.ops.flatMap((op) => (op.kind === "write-file" ? [[op.path, op.hash]] : [])),
      );
      const replan = async () =>
        planProjectedFiles(
          dummyProjection(),
          {
            ...(await input(world, "user-explode", [item!], { ownedHashes: recorded })),
            owned: ["thing"],
          },
          [item!],
        );
      expect((await replan()).ops[0]).toMatchObject({ kind: "remove-owned" });
      await writeFile(join(world.home, ".dummy/user/thing/MAIN.md"), "# my edit\n");
      await expect(replan()).rejects.toThrow("changed since it was installed");
      // A deleted installed file counts too: replacing would bring it back.
      await writeFile(join(world.home, ".dummy/user/thing/MAIN.md"), "# thing\n");
      await rm(join(world.home, ".dummy/user/thing/nested/extra.txt"));
      await expect(replan()).rejects.toThrow("nested/extra.txt");
    });
  });

  test("an owned destination deleted entirely is refused, a new one is not", async () => {
    await withWorld({}, async (world) => {
      const [item] = await dummyItems(world, ["thing"]);
      const first = await planDummy(dummyProjection(), await input(world, "user-explode", [item!]));
      await (await apply(world, first)).commit();
      const recorded = Object.fromEntries(
        first.ops.flatMap((op) => (op.kind === "write-file" ? [[op.path, op.hash]] : [])),
      );
      await rm(join(world.home, ".dummy/user/thing"), { force: true, recursive: true });
      const replan = async (items: KeptItem[]) =>
        planProjectedFiles(
          dummyProjection(),
          {
            ...(await input(world, "user-explode", items, { ownedHashes: recorded })),
            owned: ["thing"],
          },
          items,
        );
      await expect(replan([item!])).rejects.toThrow("was deleted since it was installed");
      // A capability the receipt never recorded is simply installed.
      const [fresh] = await dummyItems(world, ["other"]);
      expect((await replan([fresh!])).ops.length).toBeGreaterThan(0);
    });
  });

  test("an owned file replaced by a directory is refused, not replaced", async () => {
    await withWorld({}, async (world) => {
      const items = await dummyItems(world, ["note.md"]);
      const first = await planDummy(dummyProjection(), await input(world, "user-explode", items));
      await (await apply(world, first)).commit();
      const recorded = Object.fromEntries(
        first.ops.flatMap((op) => (op.kind === "write-file" ? [[op.path, op.hash]] : [])),
      );
      const note = join(world.home, ".dummy/user/note.md");
      await rm(note);
      await mkdir(note);
      await expect(
        planProjectedFiles(
          dummyProjection(),
          {
            ...(await input(world, "user-explode", items, { ownedHashes: recorded })),
            owned: ["note.md"],
          },
          items,
        ),
      ).rejects.toThrow("changed since it was installed");
    });
  });

  test("a marker file whose parent is swapped for a symlink is not written through it", async () => {
    await withWorld({}, async (world) => {
      await writeFiles(world.repo, { "docs/AGENTS.md": "# docs\n" });
      const items = await dummyItems(world, ["note.md"]);
      const plan = await planDummy(
        dummyProjection("docs/AGENTS.md"),
        await input(world, "repo-materialize", items, { allowMarkerBlock: true }),
      );
      const outside = join(world.root, "outside-docs");
      await rename(join(world.repo, "docs"), outside);
      await symlink(outside, join(world.repo, "docs"));
      await expect(apply(world, plan)).rejects.toThrow("symlinked directory");
      expect(await readOrNull(join(outside, "AGENTS.md"))).toBe("# docs\n");
    });
  });

  test("a block the receipt records replays its consent on update", async () => {
    await withWorld({}, async (world) => {
      const items = await dummyItems(world, ["note.md"]);
      const first = await planDummy(
        dummyProjection("AGENTS.md"),
        await input(world, "repo-materialize", items, { allowMarkerBlock: true }),
      );
      await (await apply(world, first)).commit();
      const path = join(world.repo, "AGENTS.md");
      const recorded = { [markerConfigKey(path, OWNER)]: blockHash("# note.md\n") };
      const update = await planDummy(
        dummyProjection("AGENTS.md"),
        await input(world, "repo-materialize", items, { markerBlocks: recorded }),
      );
      expect(update.materialize?.blocks[0]?.expected).toBe(blockHash("# note.md\n"));
    });
  });
});

describe("shared single files", () => {
  test("a tracked AGENTS.md is policy-blocked under excluded output, marker block or not", async () => {
    await withWorld({ "AGENTS.md": "# team\n" }, async (world) => {
      const asFile: RoleProjection = { destination: () => "", role: DUMMY };
      const source = join(world.root, "AGENTS.md");
      await writeFile(source, "# generated\n");
      const items = [{ id: "agents", name: "AGENTS.md", role: DUMMY, source }];
      await expect(
        planProjectedFiles(asFile, await input(world, "repo-materialize", items), items),
      ).rejects.toThrow(PolicyBlockedError);
      await expect(
        planDummy(
          dummyProjection("AGENTS.md"),
          await input(world, "repo-materialize", items, { allowMarkerBlock: true }),
        ),
      ).rejects.toThrow("policy-blocked");
      expect(await readOrNull(join(world.repo, "AGENTS.md"))).toBe("# team\n");
    });
  });

  test("marker blocks need opt-in, keep every other byte and refuse an edited block", async () => {
    await withWorld({}, async (world) => {
      const agents = join(world.repo, "AGENTS.md");
      const original = "# Hand-written\n\nKeep me.\n";
      await writeFile(agents, original);
      const items = await dummyItems(world, ["note.md"]);
      await expect(
        planDummy(dummyProjection("AGENTS.md"), await input(world, "repo-materialize", items)),
      ).rejects.toThrow("--allow-marker-block");

      const optIn = await input(world, "repo-materialize", items, { allowMarkerBlock: true });
      const plan = await planDummy(dummyProjection("AGENTS.md"), optIn);
      await (await apply(world, plan)).commit();
      const written = (await readOrNull(agents))!;
      expect(written.startsWith(original)).toBe(true);
      expect(findMarkerBlock(written, OWNER)?.body).toBe("# note.md\n");
      // An untracked file the user wrote is not added to the exclude block.
      const exclude = await readOrNull(join(world.repo, ".git/info/exclude"));
      expect(exclude === null || readExcludeBlock(exclude) === null).toBe(true);

      await writeFile(agents, written.replace("# note.md", "# edited by hand"));
      await expect(planDummy(dummyProjection("AGENTS.md"), optIn)).rejects.toThrow(
        MarkerBlockTamperedError,
      );
    });
  });

  test("committed output may place an opted-in block in a tracked shared file", async () => {
    const tracked = {
      "AGENTS.md": "# team\n",
      "ai-skills.yaml": "policy:\n  repoMaterialize: committed\n",
    };
    await withWorld(tracked, async (world) => {
      const items = await dummyItems(world, ["note.md"]);
      const plan = await planDummy(
        dummyProjection("AGENTS.md"),
        await input(world, "repo-materialize", items, { allowMarkerBlock: true }),
      );
      await (await apply(world, plan)).commit();
      const text = (await readOrNull(join(world.repo, "AGENTS.md")))!;
      expect(text.startsWith("# team\n")).toBe(true);
      expect(findMarkerBlock(text, OWNER)).not.toBeNull();
    });
  });
});

describe("journal coverage", () => {
  test("a failed apply restores the exclude file and the marker-block file from preimages", async () => {
    await withWorld({}, async (world) => {
      const agents = join(world.repo, "AGENTS.md");
      const exclude = join(world.repo, ".git/info/exclude");
      await writeFile(agents, "# mine\n");
      const excludeBefore = await readOrNull(exclude);
      const items = await dummyItems(world, ["thing"]);
      const files = await planDummy(
        dummyProjection(),
        await input(world, "repo-materialize", items),
      );
      const blockItems = await dummyItems(world, ["note.md"]);
      const block = await planDummy(
        dummyProjection("AGENTS.md"),
        await input(world, "repo-materialize", blockItems, { allowMarkerBlock: true }),
      );
      const combined: AdapterPlan = {
        ...files,
        ops: [...files.ops, ...block.ops],
        roots: [...files.roots, ...block.roots],
      };
      const shared = combined.ops.filter((op) => op.kind === "write-file" && op.shared);
      expect(shared.length).toBe(2);
      // A failing op after both shared edits forces compensation of each of them.
      const failing: AdapterPlan = {
        ...combined,
        ops: [...combined.ops, { kind: "mkdir", path: join(world.repo, ".dummy/late") }],
        roots: [...combined.roots, join(world.repo, ".dummy")],
      };
      await expect(apply(world, failing, failing.ops.length - 1)).rejects.toThrow(
        "injected failure",
      );
      expect(await readOrNull(agents)).toBe("# mine\n");
      expect(await readOrNull(exclude)).toBe(excludeBefore);
      expect(await readOrNull(join(world.repo, ".dummy/repo/thing/MAIN.md"))).toBeNull();

      // A committed apply can still be undone from its journal.
      const txn = await apply(world, combined);
      expect(findMarkerBlock((await readOrNull(agents))!, OWNER)).not.toBeNull();
      await txn.rollback();
      expect(await readOrNull(agents)).toBe("# mine\n");
      expect(await readOrNull(exclude)).toBe(excludeBefore);
    });
  });
});
