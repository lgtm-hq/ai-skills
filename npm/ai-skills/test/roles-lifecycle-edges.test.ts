/**
 * Edge cases of role delivery across removal, rollback, update, shared files
 * and worktrees, each through the public install, update, remove and
 * rollback functions.
 */
import { describe, expect, test } from "bun:test";
import { mkdir, readFile, rename, symlink, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { parse } from "yaml";

import { envelopeRoot } from "../lib/adapters/envelope.ts";
import { nodeReadOnlyFs } from "../lib/adapters/fs.ts";
import { ADAPTERS } from "../lib/adapters/index.ts";
import { readReceipt, scopeStateDir } from "../lib/journal/receipts.ts";
import { rollbackGeneration } from "../lib/journal/rollback.ts";
import { readExcludeBlock } from "../lib/modes/git-exclude.ts";
import { findMarkerBlock } from "../lib/modes/marker-block.ts";
import { parseInstruction, projectInstruction } from "../lib/roles/instruction.ts";
import { splitFrontmatter } from "../lib/roles/semantics.ts";
import {
  ACCEPT_DEPLOY,
  DEPLOY,
  installWith,
  PLUGIN,
  removeUser,
  RULE,
  withWorld,
  writeCatalog,
} from "./fixtures/role-world.ts";
import { git, gitStatus, readOrNull, removeFrom, updateIn } from "./fixtures/repo-world.ts";
import type { RepoWorld } from "./fixtures/repo-world.ts";

const env = (world: RepoWorld) => ({ cwd: world.repo, home: world.home });

const excludeEntries = async (world: RepoWorld) =>
  readExcludeBlock((await readOrNull(join(world.repo, ".git/info/exclude"))) ?? "")?.entries ?? [];

describe("user role removal and its rollback stay inside the home", () => {
  test("a symlinked ~/.codex is refused before its AGENTS.md block is removed", async () => {
    await withWorld({}, async (world) => {
      await installWith(world, { agents: ["codex"], items: [RULE], scope: "user", skills: [] });
      const codex = join(world.home, ".codex");
      const moved = join(world.root, "moved-codex");
      await rename(codex, moved);
      await symlink(moved, codex);
      const before = await readOrNull(join(moved, "AGENTS.md"));
      expect(findMarkerBlock(before!, "plugin")).not.toBeNull();
      await expect(removeUser(world)).rejects.toThrow("symlinked directory");
      expect(await readOrNull(join(moved, "AGENTS.md"))).toBe(before);
    });
  });

  test("rolling back a removal never restores a rule through a symlinked rules directory", async () => {
    await withWorld({}, async (world) => {
      await installWith(world, { agents: ["cursor"], items: [RULE], scope: "user" });
      await removeUser(world);
      const rules = join(world.home, ".cursor/rules");
      expect(await readOrNull(join(rules, "conventions.mdc"))).toBeNull();
      const outside = join(world.root, "outside-rules");
      await mkdir(outside, { recursive: true });
      await rename(rules, join(world.root, "old-rules")).catch(() => {});
      await symlink(outside, rules);
      await expect(
        rollbackGeneration({ env: env(world), report: () => {}, scope: "global" }),
      ).rejects.toThrow("symlinked directory");
      expect(await readOrNull(join(outside, "conventions.mdc"))).toBeNull();
    });
  });
});

describe("update keeps role-only installs", () => {
  for (const agent of ["cursor", "codex"]) {
    test(`a ${agent} role-only package survives update and is removable`, async () => {
      await withWorld({}, async (world) => {
        await installWith(world, { agents: [agent], items: [RULE], skills: [] });
        const target =
          agent === "cursor"
            ? join(world.repo, ".cursor/rules/conventions.mdc")
            : join(world.repo, "AGENTS.md");
        expect(await readOrNull(target)).not.toBeNull();
        expect((await updateIn(world)).pruned).toEqual([]);
        expect(await readOrNull(target)).not.toBeNull();
        const receipt = (await readReceipt("project", env(world)))!;
        expect(Object.keys(receipt.plugins)).toEqual(["plugin"]);
        expect(await removeFrom(world)).toEqual(["plugin"]);
        expect(await readOrNull(target)).toBeNull();
      });
    });
  }
});

describe("organization policy and role-only installs", () => {
  test("an instruction-only install needs only the instruction role", async () => {
    await withWorld({}, async (world) => {
      await writeFile(
        join(world.root, "policy.yaml"),
        "apiVersion: ai-skills.dev/policy/v1\nroles: {allow: [instruction]}\n",
      );
      await installWith(world, { agents: ["cursor"], items: [RULE], policy: "system", skills: [] });
      expect(await readOrNull(join(world.repo, ".cursor/rules/conventions.mdc"))).toContain(
        "alwaysApply: true",
      );
      // A package that does carry skills still needs the skill role.
      await expect(
        installWith(world, { agents: ["cursor"], items: [RULE], policy: "system" }),
      ).rejects.toThrow("policy-blocked: role skill");
    });
  });
});

describe("Cursor plugin manifests are replaced only while they are ours", () => {
  test("an edited or unrecorded .cursor-plugin manifest is kept", async () => {
    await withWorld({}, async (world) => {
      await writeCatalog(world);
      const native = { agents: ["cursor"], mode: "native-plugin" as const, scope: "user" as const };
      await installWith(world, { ...native, items: [RULE] });
      const manifest = join(
        world.home,
        ".cursor/plugins/local",
        PLUGIN,
        ".cursor-plugin/plugin.json",
      );
      const edited = JSON.stringify({ ...JSON.parse((await readOrNull(manifest))!), x: 1 });
      await writeFile(manifest, edited);
      const notes: string[] = [];
      await installWith(world, {
        ...native,
        items: [RULE],
        skills: ["zeta-alpha", "zeta-beta"],
        warn: (line) => notes.push(line),
      });
      expect(await readOrNull(manifest)).toBe(edited);
      expect(notes.join("\n")).toContain(`kept ${manifest}`);

      // An upgrade finding a Cursor manifest its receipt never recorded keeps it.
      const { dir } = await scopeStateDir("global", env(world));
      const receiptPath = join(dir, "receipt.json");
      const receipt = JSON.parse(await readFile(receiptPath, "utf8"));
      delete receipt.paths[manifest];
      await writeFile(receiptPath, JSON.stringify(receipt));
      await writeFile(manifest, '{"name": "mine"}\n');
      await installWith(world, { ...native, items: [RULE], skills: ["zeta-alpha"] });
      expect(await readOrNull(manifest)).toBe('{"name": "mine"}\n');
    });
  });
});

describe("marker rollback", () => {
  test("rolling back a block in a committed, tracked AGENTS.md succeeds", async () => {
    await withWorld(
      { "AGENTS.md": "intro\n", "ai-skills.yaml": "policy:\n  repoMaterialize: committed\n" },
      async (world) => {
        await installWith(world, { agents: ["codex"], items: [RULE] });
        expect(
          findMarkerBlock((await readOrNull(join(world.repo, "AGENTS.md")))!, PLUGIN),
        ).not.toBeNull();
        await rollbackGeneration({ env: env(world), report: () => {}, scope: "project" });
        expect(await readOrNull(join(world.repo, "AGENTS.md"))).toBe("intro\n");
      },
    );
  });

  test("rolling back a retirement restores the block around later edits", async () => {
    await withWorld({}, async (world) => {
      const agents = join(world.repo, "AGENTS.md");
      await writeFile(agents, "intro\n");
      await installWith(world, { agents: ["codex"], items: [RULE] });
      const block = findMarkerBlock((await readOrNull(agents))!, PLUGIN)!.body;
      await installWith(world, { agents: ["codex"], items: [] });
      expect(await readOrNull(agents)).toBe("intro\n");
      await writeFile(agents, "intro\nfooter\n");
      const result = await rollbackGeneration({
        env: env(world),
        report: () => {},
        scope: "project",
      });
      expect(result.kept).toEqual([]);
      const text = (await readOrNull(agents))!;
      expect(text.startsWith("intro\nfooter\n")).toBe(true);
      expect(findMarkerBlock(text, PLUGIN)?.body).toBe(block);
      const receipt = (await readReceipt("project", env(world)))!;
      expect(Object.keys(receipt.configKeys).some((key) => key.endsWith(`#${PLUGIN}`))).toBe(true);
    });
  });
});

describe("a generated AGENTS.md belongs to whichever blocks remain", () => {
  test("removing its creator first still removes it with the last block", async () => {
    await withWorld({}, async (world) => {
      await installWith(world, { agents: ["codex"], items: [RULE], skills: ["zeta-alpha"] });
      await installWith(world, { agents: ["codex"], items: [RULE], skills: ["zeta-beta"] });
      await removeFrom(world, world.repo, ["zeta-alpha"]);
      expect(await readOrNull(join(world.repo, "AGENTS.md"))).not.toBeNull();
      await removeFrom(world, world.repo, ["zeta-beta"]);
      expect(await readOrNull(join(world.repo, "AGENTS.md"))).toBeNull();
      expect(await excludeEntries(world)).not.toContain("/AGENTS.md");
    });
  });

  test("a file that existed empty before any block survives", async () => {
    await withWorld({}, async (world) => {
      await writeFile(join(world.repo, "AGENTS.md"), "");
      await installWith(world, { agents: ["codex"], items: [RULE], skills: ["zeta-alpha"] });
      await installWith(world, { agents: ["codex"], items: [RULE], skills: ["zeta-beta"] });
      await removeFrom(world, world.repo, ["zeta-alpha"]);
      await removeFrom(world, world.repo, ["zeta-beta"]);
      expect(await readOrNull(join(world.repo, "AGENTS.md"))).toBe("");
    });
  });
});

describe("retirement keeps exactly the excludes still needed", () => {
  test("another worktree's generated AGENTS.md stays hidden", async () => {
    await withWorld({}, async (world) => {
      const tree = join(world.root, "tree");
      await git(world.repo, "worktree", "add", "-q", tree, "-b", "side");
      await installWith(world, { agents: ["codex"], items: [RULE] });
      await installWith(world, { agents: ["codex"], cwd: tree, items: [RULE] });
      await installWith(world, { agents: ["codex"], items: [] });
      expect(await readOrNull(join(world.repo, "AGENTS.md"))).toBeNull();
      expect(await readOrNull(join(tree, "AGENTS.md"))).not.toBeNull();
      expect(await excludeEntries(world)).toContain("/AGENTS.md");
      expect(await gitStatus(tree)).toEqual([]);
    });
  });

  test("a retired rule's exclude goes in a single worktree", async () => {
    await withWorld({}, async (world) => {
      await installWith(world, { agents: ["cursor"], items: [RULE] });
      expect(await excludeEntries(world)).toContain("/.cursor/rules/conventions.mdc");
      await installWith(world, { agents: ["cursor"], items: [] });
      expect(await readOrNull(join(world.repo, ".cursor/rules/conventions.mdc"))).toBeNull();
      expect(await excludeEntries(world)).not.toContain("/.cursor/rules/conventions.mdc");
    });
  });
});

describe("loss records follow the complete inventory", () => {
  test("a record for unowned content clears only with an explicit empty inventory", async () => {
    await withWorld({ "ai-skills.yaml": ACCEPT_DEPLOY }, async (world) => {
      const command = join(world.repo, ".cursor/commands/deploy.md");
      await installWith(world, { agents: ["cursor"], items: [DEPLOY] });
      const rendered = (await readOrNull(command))!;
      await removeFrom(world);
      await mkdir(join(world.repo, ".cursor/commands"), { recursive: true });
      await writeFile(command, rendered);
      await installWith(world, { agents: ["cursor"], items: [DEPLOY] });
      const key = `${PLUGIN}/cursor/workflow/deploy`;
      expect((await readReceipt("project", env(world)))!.projections?.[key]).toBeDefined();
      await writeFile(command, "deleted by the user\n");
      await installWith(world, { agents: ["cursor"], skills: ["zeta-alpha", "zeta-beta"] });
      expect((await readReceipt("project", env(world)))!.projections?.[key]).toBeDefined();
      await installWith(world, { agents: ["cursor"], items: [] });
      expect((await readReceipt("project", env(world)))!.projections?.[key]).toBeUndefined();
    });
  });
});

describe("generated frontmatter keeps its types", () => {
  test("numeric-looking globs and descriptions stay strings", () => {
    for (const [source, field, value] of [
      ['---\npaths: ["123"]\n---\nBody\n', "globs", "123"],
      ['---\npaths: ["1e3", "2026-01-01"]\n---\nBody\n', "globs", "1e3,2026-01-01"],
      ['---\ndescription: "123"\nalwaysApply: false\n---\nBody\n', "description", "123"],
      ['---\ndescription: "null"\nalwaysApply: false\n---\nBody\n', "description", "null"],
    ] as const) {
      const rule = projectInstruction(
        parseInstruction(source, "markdown-instruction", "x"),
        "cursor-rule",
      );
      const header = /^---\n([\s\S]*?)\n---/.exec(rule.output.content)![1]!;
      for (const version of ["1.1", "1.2"] as const) {
        expect((parse(header, { version }) as Record<string, unknown>)[field]).toBe(value);
      }
      expect(splitFrontmatter(rule.output.content, "rule").data[field]).toBe(value);
    }
  });

  test("a brace expansion in a comma-separated paths string stays one pattern", () => {
    const source = '---\npaths: "src/{a,b}/**, test/**"\n---\nBody\n';
    const instruction = parseInstruction(source, "markdown-instruction", "x");
    expect(instruction.activation).toEqual({ globs: ["src/{a,b}/**", "test/**"], kind: "glob" });
    // Cursor splits globs on commas, so the brace pattern cannot be carried.
    expect(() => projectInstruction(instruction, "cursor-rule")).toThrow("contains a comma");
    expect(projectInstruction(instruction, "agents-md").lost[0]?.from).toBe(
      "glob-scoped (src/{a,b}/**, test/**)",
    );
  });
});

describe("a native CLI envelope never sweeps role entries", () => {
  test("without an inventory, role files in the envelope are left alone", async () => {
    await withWorld({}, async (world) => {
      const home = { cwd: world.repo, home: world.home };
      const pluginDir = join(envelopeRoot("claude-code", home), PLUGIN);
      await mkdir(join(pluginDir, "rules"), { recursive: true });
      const rule = join(pluginDir, "rules", "conventions.mdc");
      await writeFile(rule, "installed earlier\n");
      const plan = await ADAPTERS.forHost("claude-code", "native-plugin")!.plan({
        env: home,
        fs: nodeReadOnlyFs,
        host: "claude-code",
        kept: {
          description: "",
          pluginId: PLUGIN,
          skills: [{ name: "zeta-alpha", source: world.sources["zeta-alpha"]! }],
          version: "1",
        },
        mode: "native-plugin",
        options: {},
        owned: [],
        role: "skill",
        scope: "user",
      });
      const touched = plan.ops.flatMap((op) => (op.kind === "host-exec" ? [] : [op.path]));
      expect(touched).not.toContain(rule);
    });
  });
});
