import { describe, expect, test } from "bun:test";
import { readdir, writeFile } from "node:fs/promises";
import { join } from "node:path";

import type { KeptItem } from "../lib/adapters/types.ts";
import { removeSkills } from "../lib/gateway-commands.ts";
import { install } from "../lib/install.ts";
import { readReceipt } from "../lib/journal/receipts.ts";
import { rollbackGeneration } from "../lib/journal/rollback.ts";
import { findMarkerBlock } from "../lib/modes/marker-block.ts";
import { PACKAGE_ROOT } from "../lib/paths.ts";
import {
  createRepoWorld,
  dropRepoWorld,
  gitStatus,
  readOrNull,
  removeFrom,
  REPO_SKILLS,
  writeFiles,
} from "./fixtures/repo-world.ts";
import type { RepoWorld } from "./fixtures/repo-world.ts";

const FIXTURES = join(PACKAGE_ROOT, "test", "fixtures", "roles");
const PLUGIN = "zeta-alpha";
const ORIGINAL_AGENTS = "# Hand-written\n\nKeep every byte.\n";

function item(role: KeptItem["role"], id: string, file: string, dialect?: string): KeptItem {
  return {
    ...(dialect ? { dialect } : {}),
    id,
    name: id,
    role,
    source: join(FIXTURES, file),
  };
}

/** Cursor receives every projected role; Codex only an always-on instruction. */
const CURSOR_ITEMS: KeptItem[] = [
  item("instruction", "conventions", "always.md"),
  item("instruction", "migrations", "on-request.mdc", "cursor-rule"),
  item("workflow", "ship", "ship.md"),
  item("workflow", "summarize", "summarize.md"),
  item("workflow", "deploy", "deploy.md"),
];
const CODEX_ITEMS: KeptItem[] = [item("instruction", "conventions", "always.md")];

const ACCEPT_DEPLOY =
  "apiVersion: ai-skills.dev/v1\noverrides:\n  projection:\n" +
  `    - capability: lgtm-hq/${PLUGIN}:workflow/deploy\n      field: permissions\n`;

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

async function installRoles(
  world: RepoWorld,
  agents: string[],
  roleItems: KeptItem[],
): Promise<void> {
  await install(
    {
      agents,
      allowMarkerBlock: true,
      bundle: null,
      copy: false,
      global: false,
      mode: "repo-materialize",
      onConflict: null,
      project: true,
      skills: REPO_SKILLS,
      vendor: null,
      yes: true,
    },
    async () => {
      throw new Error("skills CLI must not run");
    },
    () => new Date("2026-12-15T00:00:00.000Z"),
    { cwd: world.repo, home: world.home },
    {
      profilePath: world.profile,
      roleItems,
      sourceRoot: null,
      sourceSkills: world.sources,
      warn: () => {},
    },
  );
}

/**
 * Install the Cursor roles, then (as a second plugin generation of the same
 * package on another host) the Codex marker block.
 */
async function installBoth(world: RepoWorld): Promise<void> {
  await installRoles(world, ["cursor"], CURSOR_ITEMS);
  await installRoles(world, ["codex"], CODEX_ITEMS);
  const agents = (await readOrNull(join(world.repo, "AGENTS.md")))!;
  expect(agents.startsWith(ORIGINAL_AGENTS)).toBe(true);
  expect(findMarkerBlock(agents, PLUGIN)?.body).toBe(
    "# Team conventions\n\nPrefer small, reviewed changes.\n",
  );
}

/** Bytes of every role destination and shared file the install may touch. */
async function snapshotRepo(world: RepoWorld): Promise<Record<string, string | null>> {
  const paths = [
    "AGENTS.md",
    ".git/info/exclude",
    ".cursor/rules/conventions.mdc",
    ".cursor/rules/migrations.mdc",
    ".cursor/commands/ship.md",
    ".cursor/commands/summarize.md",
    ".cursor/commands/deploy.md",
  ];
  const state: Record<string, string | null> = {};
  for (const path of paths) {
    state[path] = await readOrNull(join(world.repo, path));
  }
  return state;
}

describe("role delivery through a full install", () => {
  test("records accepted and narrowing losses in the receipt", async () => {
    await withWorld({ "ai-skills.yaml": ACCEPT_DEPLOY }, async (world) => {
      await installRoles(world, ["cursor"], CURSOR_ITEMS);

      expect(await readOrNull(join(world.repo, ".cursor/rules/conventions.mdc"))).toContain(
        "alwaysApply: true",
      );
      expect(await readOrNull(join(world.repo, ".cursor/commands/ship.md"))).toContain(
        "Ship $ARGUMENTS",
      );
      // Excluded output: nothing new shows up for git.
      expect(await gitStatus(world.repo)).toEqual([]);

      const receipt = await readReceipt("project", { cwd: world.repo, home: world.home });
      const records = Object.values(receipt!.projections ?? {}).map((record) => ({
        accepted: record.accepted.map((loss) => loss.field),
        capability: record.capability,
        host: record.host,
        narrowed: record.narrowed.map((loss) => loss.field),
      }));
      expect(records.sort((left, right) => (left.capability < right.capability ? -1 : 1))).toEqual([
        {
          accepted: ["permissions"],
          capability: `lgtm-hq/${PLUGIN}:workflow/deploy`,
          host: "cursor",
          narrowed: [],
        },
        {
          accepted: [],
          capability: `lgtm-hq/${PLUGIN}:workflow/summarize`,
          host: "cursor",
          narrowed: ["invocation"],
        },
      ]);
      // Role entries are owned by path in the receipt.
      expect(receipt!.paths[join(world.repo, ".cursor/rules/migrations.mdc")]?.owner).toBe(PLUGIN);
    });
  });

  test("an unaccepted widening loss rejects the whole install before any write", async () => {
    await withWorld({}, async (world) => {
      const before = await snapshotRepo(world);
      await expect(installRoles(world, ["cursor"], CURSOR_ITEMS)).rejects.toThrow(
        `lgtm-hq/${PLUGIN}:workflow/deploy → cursor (repo-materialize, project):\n` +
          "  lost tool restriction",
      );
      // Codex has no verified workflow route: that alone also rejects.
      await expect(
        installRoles(world, ["codex"], [item("workflow", "ship", "ship.md")]),
      ).rejects.toThrow("workflow → codex (repo-materialize, project) is unverified");
      expect(await snapshotRepo(world)).toEqual(before);
      expect(await readOrNull(join(world.repo, ".codex/skills/zeta-alpha/SKILL.md"))).toBeNull();
      expect(await readReceipt("project", { cwd: world.repo, home: world.home })).toBeNull();
    });
  });

  test("a glob-scoped instruction is rejected for an always-on AGENTS.md", async () => {
    await withWorld({}, async (world) => {
      await expect(
        installRoles(world, ["codex"], [item("instruction", "typescript", "glob-scoped.md")]),
      ).rejects.toThrow(
        "lost activation scope (glob-scoped (src/**/*.ts, test/**/*.ts) → always-on)",
      );
      expect(await readOrNull(join(world.repo, "AGENTS.md"))).toBeNull();
    });
  });

  test("remove restores the marker-block file and role files byte for byte", async () => {
    await withWorld({ "ai-skills.yaml": ACCEPT_DEPLOY }, async (world) => {
      await writeFile(join(world.repo, "AGENTS.md"), ORIGINAL_AGENTS);
      const before = await snapshotRepo(world);
      await installBoth(world);
      expect(await snapshotRepo(world)).not.toEqual(before);

      await removeFrom(world);
      expect(await snapshotRepo(world)).toEqual(before);
      expect(await readdir(join(world.repo, ".cursor")).catch(() => [])).not.toContain("rules");
      expect(await gitStatus(world.repo)).toEqual(["?? AGENTS.md"]);
      const receipt = await readReceipt("project", { cwd: world.repo, home: world.home });
      expect(receipt?.projections).toBeUndefined();
    });
  });

  test("an edited role file is kept on remove", async () => {
    await withWorld({}, async (world) => {
      await installRoles(world, ["cursor"], [item("instruction", "conventions", "always.md")]);
      const rule = join(world.repo, ".cursor/rules/conventions.mdc");
      await writeFile(rule, "edited by hand\n");
      await removeFrom(world);
      expect(await readOrNull(rule)).toBe("edited by hand\n");
    });
  });

  test("rollback restores the marker-block file and role files byte for byte", async () => {
    await withWorld({ "ai-skills.yaml": ACCEPT_DEPLOY }, async (world) => {
      await writeFile(join(world.repo, "AGENTS.md"), ORIGINAL_AGENTS);
      const before = await snapshotRepo(world);
      await installRoles(world, ["cursor"], CURSOR_ITEMS);
      await rollbackGeneration({
        env: { cwd: world.repo, home: world.home },
        report: () => {},
        scope: "project",
      });
      expect(await snapshotRepo(world)).toEqual(before);
      await installRoles(world, ["codex"], CODEX_ITEMS);
      expect(
        findMarkerBlock((await readOrNull(join(world.repo, "AGENTS.md")))!, PLUGIN),
      ).not.toBeNull();
      await rollbackGeneration({
        env: { cwd: world.repo, home: world.home },
        report: () => {},
        scope: "project",
      });
      expect(await snapshotRepo(world)).toEqual(before);
      const receipt = await readReceipt("project", { cwd: world.repo, home: world.home });
      expect(receipt?.projections).toBeUndefined();
    });
  });
});

describe("role entries in a native Cursor plugin", () => {
  test("install places them in the envelope and remove takes them with the tree", async () => {
    await withWorld({}, async (world) => {
      const catalog = join(world.root, "catalog");
      for (const skill of REPO_SKILLS) {
        await writeFiles(join(catalog, "skills", skill), { "SKILL.md": `# ${skill}\n` });
      }
      await install(
        {
          agents: ["cursor"],
          bundle: null,
          copy: false,
          global: true,
          mode: "native-plugin",
          onConflict: null,
          project: false,
          skills: REPO_SKILLS,
          vendor: null,
          yes: true,
        },
        async () => {
          throw new Error("skills CLI must not run");
        },
        () => new Date("2026-12-15T00:00:00.000Z"),
        { cwd: world.repo, home: world.home },
        {
          hostCapabilities: { cursor: "native" },
          profilePath: world.profile,
          roleItems: [
            item("instruction", "conventions", "always.md"),
            item("specialist", "reviewer", "reviewer.md"),
            item("workflow", "ship", "ship.md"),
          ],
          sourceRoot: catalog,
          warn: () => {},
        },
      );
      const pluginDir = join(world.home, ".cursor/plugins/local", PLUGIN);
      expect((await readdir(pluginDir)).sort()).toEqual([
        ".claude-plugin",
        ".cursor-plugin",
        "agents",
        "commands",
        "rules",
        "skills",
      ]);
      expect(await readOrNull(join(pluginDir, "commands/ship.md"))).toContain("Ship $ARGUMENTS");

      await removeSkills(
        { agents: [], global: true, project: false, skills: [], yes: true },
        { lockEnvironment: { cwd: world.repo, home: world.home }, warn: () => {} },
      );
      expect(await readOrNull(join(pluginDir, "commands/ship.md"))).toBeNull();
      expect(await readOrNull(join(pluginDir, "rules/conventions.mdc"))).toBeNull();
      expect(await readdir(join(world.home, ".cursor/plugins/local"))).toEqual([]);
    });
  });
});
