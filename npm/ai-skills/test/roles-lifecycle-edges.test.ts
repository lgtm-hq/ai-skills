/**
 * Edge cases of role delivery across removal, rollback, update, shared files
 * and worktrees, each through the public install, update, remove and
 * rollback functions.
 */
import { describe, expect, test } from "bun:test";
import {
  chmod,
  mkdir,
  mkdtemp,
  readdir,
  readFile,
  realpath,
  rename,
  rm,
  symlink,
  writeFile,
} from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { basename, dirname, join } from "node:path";
import { parse } from "yaml";

import { ownedPluginTreeFiles } from "../lib/adapters/cursor/drop.ts";
import { envelopeRoot } from "../lib/adapters/envelope.ts";
import { nodeReadOnlyFs, sha256 } from "../lib/adapters/fs.ts";
import { ADAPTERS } from "../lib/adapters/index.ts";
import type { ReadOnlyFs } from "../lib/adapters/types.ts";
import { liveRoleHosts, updateSkills } from "../lib/gateway-commands.ts";
import { readReceipt, receiptView, scopeStateDir } from "../lib/journal/receipts.ts";
import { rollbackGeneration } from "../lib/journal/rollback.ts";
import { readExcludeBlock } from "../lib/modes/git-exclude.ts";
import { findMarkerBlock, upsertMarkerBlock } from "../lib/modes/marker-block.ts";
import { withStateSession } from "../lib/journal/recover.ts";
import { isLegacyManifest } from "../lib/adapters/cursor/drop-adapter.ts";
import { parseInstruction, projectInstruction } from "../lib/roles/instruction.ts";
import { parseWorkflow, projectWorkflow } from "../lib/roles/workflow.ts";
import {
  gateProjection,
  ProjectionRejectedError,
  splitFrontmatter,
} from "../lib/roles/semantics.ts";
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
import {
  ageReceipt,
  git,
  gitStatus,
  readOrNull,
  removeFrom,
  updateIn,
} from "./fixtures/repo-world.ts";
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

describe("a hand-removed marker block no longer keeps a role-only package", () => {
  test("Codex: AGENTS.md without the package's own block is pruned on update", async () => {
    await withWorld({}, async (world) => {
      await installWith(world, { agents: ["codex"], items: [RULE], skills: [] });
      const agents = join(world.repo, "AGENTS.md");
      // Another tool's block and the user's notes stay; only ours is gone.
      await writeFile(agents, "notes\n");
      expect((await updateIn(world)).pruned).toEqual(["plugin"]);
    });
  });
});

describe("a case-only rename retires the old spelling only when it is another file", () => {
  /**
   * A view of the real filesystem that answers for `guide.mdc` as a
   * case-sensitive volume would (absent) or as a case-insensitive one would
   * (the very file `Guide.mdc`), so both behaviours run on any host.
   */
  const caseView = (sensitive: boolean): ReadOnlyFs => {
    const map = (path: string) =>
      basename(path) === "guide.mdc" ? join(dirname(path), "Guide.mdc") : path;
    const absent = (path: string) =>
      Object.assign(new Error(`ENOENT: no such file or directory, lstat '${path}'`), {
        code: "ENOENT",
      });
    const read =
      <T>(call: (path: string) => Promise<T>) =>
      (path: string) =>
        basename(path) === "guide.mdc" && sensitive
          ? Promise.reject(absent(path))
          : call(map(path));
    return {
      ...nodeReadOnlyFs,
      lstat: read(nodeReadOnlyFs.lstat),
      readFile: read(nodeReadOnlyFs.readFile),
      stat: read(nodeReadOnlyFs.stat),
    };
  };

  for (const sensitive of [true, false]) {
    test(`${sensitive ? "case-sensitive" : "case-insensitive"} volume`, async () => {
      await withWorld({}, async (world) => {
        const rules = join(world.home, ".cursor/rules");
        const input = (name: string, fs: ReadOnlyFs, owned: Record<string, string> = {}) => ({
          env: { cwd: world.repo, home: world.home },
          fs,
          host: "cursor",
          kept: {
            description: "",
            items: [{ ...RULE, name }],
            pluginId: PLUGIN,
            skills: [],
            version: "1",
          },
          mode: "user-explode" as const,
          options: {
            ownedHashes: owned,
            ownerOf: Object.fromEntries(Object.keys(owned).map((path) => [path, PLUGIN])),
          },
          owned: [],
          role: "instruction" as const,
          scope: "user" as const,
        });
        const adapter = ADAPTERS.forHost("cursor", "user-explode")!;
        // The installed rule, under its old spelling.
        const first = await adapter.plan(input("Guide", nodeReadOnlyFs));
        const write = first.ops.find((op) => op.kind === "write-file")!;
        expect(write.kind === "write-file" && write.path).toBe(join(rules, "Guide.mdc"));
        await mkdir(rules, { recursive: true });
        await writeFile(join(rules, "Guide.mdc"), write.kind === "write-file" ? write.content : "");
        const owned = { [join(rules, "Guide.mdc")]: write.kind === "write-file" ? write.hash : "" };

        const plan = await adapter.plan(input("guide", caseView(sensitive), owned));
        const removals = plan.ops.flatMap((op) => (op.kind === "remove-owned" ? [op.path] : []));
        const writes = plan.ops.flatMap((op) => (op.kind === "write-file" ? [op.path] : []));
        // Two files (case-sensitive): the new spelling is written and the
        // owned old one retires. One file (case-insensitive): the owned entry
        // is replaced in place, removed before the new spelling is written, so
        // the replacement itself is never deleted.
        expect(removals).toEqual([join(rules, "Guide.mdc")]);
        expect(writes).toEqual([join(rules, "guide.mdc")]);
        const order = plan.ops.flatMap((op) => (op.kind === "host-exec" ? [] : [op.kind]));
        expect(order.indexOf("remove-owned")).toBeLessThan(order.indexOf("write-file"));
        expect(sensitive || removals.length === 1).toBe(true);
      });
    });
  }
});

describe("another spelling of a destination already on disk is the same destination", () => {
  test("someone else's Guide.mdc collides with guide.mdc on a case-sensitive volume", async () => {
    await withWorld({}, async (world) => {
      const rules = join(world.home, ".cursor/rules");
      await mkdir(rules, { recursive: true });
      await writeFile(join(rules, "Guide.mdc"), "someone else's rule\n");
      const sensitiveView: ReadOnlyFs = {
        ...nodeReadOnlyFs,
        lstat: (path) =>
          basename(path) === "guide.mdc"
            ? Promise.reject(Object.assign(new Error("ENOENT"), { code: "ENOENT" }))
            : nodeReadOnlyFs.lstat(path),
      };
      const plan = ADAPTERS.forHost("cursor", "user-explode")!.plan({
        env: { cwd: world.repo, home: world.home },
        fs: sensitiveView,
        host: "cursor",
        kept: {
          description: "",
          items: [{ ...RULE, name: "guide" }],
          pluginId: PLUGIN,
          skills: [],
          version: "1",
        },
        mode: "user-explode",
        options: { ownedHashes: {}, ownerOf: {} },
        owned: [],
        role: "instruction",
        scope: "user",
      });
      await expect(plan).rejects.toThrow(
        `Destination collision with local or unowned content: ${join(rules, "Guide.mdc")}`,
      );
    });
  });

  test("a case-only rename on the real volume leaves one rule under the new name", async () => {
    await withWorld({}, async (world) => {
      const rules = join(world.repo, ".cursor/rules");
      await installWith(world, { agents: ["cursor"], items: [{ ...RULE, name: "Guide" }] });
      // A capability keeps its recorded destination, so the new spelling
      // arrives as a new capability replacing the retired one.
      await installWith(world, {
        agents: ["cursor"],
        items: [{ ...RULE, id: "guide", name: "guide" }],
      });
      expect((await readdir(rules)).sort()).toEqual(["guide.mdc"]);
      await removeFrom(world);
      expect(await readdir(rules).catch(() => [])).toEqual([]);
    });
  });
});

describe("round 6 edges", () => {
  test("a native Cursor rule recorded under another spelling is kept, not swept", async () => {
    await withWorld({}, async (world) => {
      await writeCatalog(world);
      const native = { agents: ["cursor"], mode: "native-plugin" as const, scope: "user" as const };
      const rules = join(world.home, ".cursor/plugins/local", PLUGIN, "rules");
      await installWith(world, { ...native, items: [RULE] });
      // The receipt owns the entry as `Conventions.mdc`, the spelling on disk
      // (native names are kebab-case, so only a recorded spelling can differ).
      const { dir } = await scopeStateDir("global", env(world));
      const receiptPath = join(dir, "receipt.json");
      const receipt = JSON.parse(await readFile(receiptPath, "utf8"));
      const lower = join(rules, "conventions.mdc");
      const upper = join(rules, "Conventions.mdc");
      receipt.paths[upper] = receipt.paths[lower];
      delete receipt.paths[lower];
      await writeFile(receiptPath, JSON.stringify(receipt));
      const bytes = (await readOrNull(lower))!;
      await rename(lower, join(rules, "tmp.mdc"));
      await rename(join(rules, "tmp.mdc"), upper);

      await installWith(world, { ...native, items: [RULE] });
      // One rule, under the kept spelling, on any volume.
      expect((await readdir(rules)).sort()).toEqual(["conventions.mdc"]);
      expect(await readOrNull(lower)).toBe(bytes);
    });
  });

  test("user-invocable: false is read, and dropping it is a widening loss", () => {
    const source =
      "---\ndescription: Background sync\nuser-invocable: false\n---\n# Sync\n\nSync.\n";
    const workflow = parseWorkflow(source, "claude-code-command", "x");
    expect(workflow.invocation).toBe("model-only");
    const { lost } = projectWorkflow(workflow, "cursor-command");
    expect(lost).toEqual([
      { effect: "widening", field: "invocation", from: "model-only", to: "user-only" },
    ]);
    const subject = {
      host: "cursor",
      id: "sync",
      mode: "user-explode" as const,
      owner: PLUGIN,
      publisher: "lgtm-hq",
      role: "workflow" as const,
      scope: "user" as const,
    };
    expect(() => gateProjection(subject, lost)).toThrow(ProjectionRejectedError);
    expect(
      gateProjection(subject, lost, [
        { capability: `lgtm-hq/${PLUGIN}:workflow/sync`, field: "invocation" },
      ]).accepted,
    ).toEqual(lost);
    expect(() =>
      parseWorkflow(
        "---\ndescription: x\ndisable-model-invocation: true\nuser-invocable: false\n---\n",
        "claude-code-command",
        "x",
      ),
    ).toThrow("leaves no invoker");
  });

  test("a cutover from file delivery to native retires the standalone rules", async () => {
    await withWorld({}, async (world) => {
      await writeCatalog(world);
      const standalone = join(world.home, ".cursor/rules/conventions.mdc");
      await installWith(world, { agents: ["cursor"], items: [RULE], scope: "user" });
      expect(await readOrNull(standalone)).not.toBeNull();
      await installWith(world, {
        agents: ["cursor"],
        items: [RULE],
        mode: "native-plugin",
        scope: "user",
      });
      expect(await readOrNull(standalone)).toBeNull();
      expect(
        await readOrNull(
          join(world.home, ".cursor/plugins/local", PLUGIN, "rules/conventions.mdc"),
        ),
      ).toContain("alwaysApply: true");
    });
    await withWorld({}, async (world) => {
      await writeCatalog(world);
      const standalone = join(world.home, ".cursor/rules/conventions.mdc");
      await installWith(world, { agents: ["cursor"], items: [RULE], scope: "user" });
      await writeFile(standalone, "edited\n");
      await installWith(world, {
        agents: ["cursor"],
        items: [RULE],
        mode: "native-plugin",
        scope: "user",
      });
      // The installed-hash check still keeps an edited entry.
      expect(await readOrNull(standalone)).toBe("edited\n");
    });
  });

  test("rollback keeps a UTF-8 byte-order mark around an edited AGENTS.md", async () => {
    await withWorld({}, async (world) => {
      const agents = join(world.repo, "AGENTS.md");
      await writeFile(agents, "\uFEFFintro\n");
      await installWith(world, { agents: ["codex"], items: [RULE] });
      await writeFile(agents, Buffer.concat([await readFile(agents), Buffer.from("footer\n")]));
      const result = await rollbackGeneration({
        env: env(world),
        report: () => {},
        scope: "project",
      });
      expect(result.kept).toEqual([]);
      const bytes = await readFile(agents);
      expect([...bytes.subarray(0, 3)]).toEqual([0xef, 0xbb, 0xbf]);
      expect(bytes.subarray(3).toString("utf8")).toBe("intro\nfooter\n");
    });
  });

  test("the legacy manifest check uses the platform's separators", () => {
    expect(isLegacyManifest("C:\\u\\p\\.claude-plugin\\plugin.json", path.win32)).toBe(true);
    expect(isLegacyManifest("/u/p/.claude-plugin/plugin.json", path.posix)).toBe(true);
    expect(isLegacyManifest("C:\\u\\p\\.cursor-plugin\\plugin.json", path.win32)).toBe(false);
    expect(isLegacyManifest("/u/p/.cursor-plugin/plugin.json", path.posix)).toBe(false);
  });

  test("only an absent role file reads as absent; other probe errors propagate", async () => {
    await withWorld({}, async (world) => {
      await installWith(world, { agents: ["cursor"], items: [RULE], skills: [] });
      const receipt = (await readReceipt("project", env(world)))!;
      const entry = receipt.plugins.plugin!;
      const failing = (code: string) => async () => {
        throw Object.assign(new Error(`${code}: probe`), { code });
      };
      for (const code of ["EACCES", "EIO"]) {
        await expect(
          liveRoleHosts("plugin", entry, receipt, "project", env(world), failing(code)),
        ).rejects.toThrow(code);
      }
      for (const code of ["ENOENT", "ENOTDIR"]) {
        expect(
          await liveRoleHosts("plugin", entry, receipt, "project", env(world), failing(code)),
        ).toEqual(new Set());
      }
      expect(await liveRoleHosts("plugin", entry, receipt, "project", env(world))).toEqual(
        new Set(["cursor"]),
      );
    });
  });

  test("an unreadable rules directory stops the update instead of pruning", async () => {
    if (process.getuid?.() === 0) {
      return; // root reads through any mode bits
    }
    await withWorld({}, async (world) => {
      await installWith(world, { agents: ["cursor"], items: [RULE], skills: [] });
      const rules = join(world.repo, ".cursor/rules");
      await chmod(rules, 0o000);
      try {
        await expect(updateIn(world)).rejects.toThrow("EACCES");
      } finally {
        await chmod(rules, 0o755);
      }
      expect(await removeFrom(world)).toEqual(["plugin"]);
      expect(await readOrNull(join(rules, "conventions.mdc"))).toBeNull();
    });
  });

  test("another spelling collides even when this package owns the exact one", async () => {
    await withWorld({}, async (world) => {
      const rules = join(world.home, ".cursor/rules");
      const adapter = ADAPTERS.forHost("cursor", "user-explode")!;
      const input = (fs: ReadOnlyFs, owned: Record<string, string>) => ({
        env: { cwd: world.repo, home: world.home },
        fs,
        host: "cursor",
        kept: {
          description: "",
          items: [{ ...RULE, name: "guide" }],
          pluginId: PLUGIN,
          skills: [],
          version: "1",
        },
        mode: "user-explode" as const,
        options: {
          ownedHashes: owned,
          ownerOf: Object.fromEntries(Object.keys(owned).map((key) => [key, PLUGIN])),
        },
        owned: [],
        role: "instruction" as const,
        scope: "user" as const,
      });
      const first = await adapter.plan(input(nodeReadOnlyFs, {}));
      const write = first.ops.find((op) => op.kind === "write-file")!;
      if (write.kind !== "write-file") {
        throw new Error("expected a write");
      }
      await mkdir(rules, { recursive: true });
      await writeFile(join(rules, "guide.mdc"), write.content);
      await writeFile(join(rules, "someone-else.txt"), "someone else's rule\n");
      // A case-sensitive volume holding both `guide.mdc` (ours) and `Guide.mdc`.
      const other = join(rules, "someone-else.txt");
      const alias = (target: string) => (basename(target) === "Guide.mdc" ? other : target);
      const view: ReadOnlyFs = {
        ...nodeReadOnlyFs,
        lstat: (target) => nodeReadOnlyFs.lstat(alias(target)),
        readFile: (target) => nodeReadOnlyFs.readFile(alias(target)),
        readdir: async (target) =>
          (await nodeReadOnlyFs.readdir(target)).map((item) =>
            item.name === "someone-else.txt" ? Object.assign(item, { name: "Guide.mdc" }) : item,
          ),
        stat: (target) => nodeReadOnlyFs.stat(alias(target)),
      };
      await expect(
        adapter.plan(input(view, { [join(rules, "guide.mdc")]: write.hash })),
      ).rejects.toThrow(join(rules, "Guide.mdc"));
    });
  });
});

describe("round 7 edges", () => {
  /** A case-sensitive view where `Guide.mdc` is a separate file, `other`. */
  const siblingView = (rules: string, other: string): ReadOnlyFs => {
    const alias = (target: string) => (target === join(rules, "Guide.mdc") ? other : target);
    return {
      ...nodeReadOnlyFs,
      lstat: (target) => nodeReadOnlyFs.lstat(alias(target)),
      readFile: (target) => nodeReadOnlyFs.readFile(alias(target)),
      readdir: async (target) =>
        (await nodeReadOnlyFs.readdir(target)).map((item) =>
          item.name === basename(other) ? Object.assign(item, { name: "Guide.mdc" }) : item,
        ),
      stat: (target) => nodeReadOnlyFs.stat(alias(target)),
    };
  };

  for (const [label, onDisk] of [
    ["an intact older version", "version A\n"],
    ["a locally edited version", "edited by hand\n"],
  ] as const) {
    test(`an owned guide.mdc (${label}) beside a sibling holding the new bytes is rejected`, async () => {
      await withWorld({}, async (world) => {
        const rules = join(world.home, ".cursor/rules");
        const adapter = ADAPTERS.forHost("cursor", "user-explode")!;
        const input = (fs: ReadOnlyFs, owned: Record<string, string>) => ({
          env: { cwd: world.repo, home: world.home },
          fs,
          host: "cursor",
          kept: {
            description: "",
            items: [{ ...RULE, name: "guide" }],
            pluginId: PLUGIN,
            skills: [],
            version: "1",
          },
          mode: "user-explode" as const,
          options: {
            ownedHashes: owned,
            ownerOf: Object.fromEntries(Object.keys(owned).map((key) => [key, PLUGIN])),
          },
          owned: [],
          role: "instruction" as const,
          scope: "user" as const,
        });
        const requested = (await adapter.plan(input(nodeReadOnlyFs, {}))).ops.find(
          (op) => op.kind === "write-file",
        )!;
        if (requested.kind !== "write-file") {
          throw new Error("expected a write");
        }
        await mkdir(rules, { recursive: true });
        // The receipt owns version A at the exact spelling; the user's sibling
        // already holds the requested bytes (version B).
        await writeFile(join(rules, "guide.mdc"), onDisk);
        await writeFile(join(rules, "sibling.txt"), requested.content);
        const owned = { [join(rules, "guide.mdc")]: sha256("version A\n") };
        await expect(
          adapter.plan(input(siblingView(rules, join(rules, "sibling.txt")), owned)),
        ).rejects.toThrow(
          `Destination collision with local or unowned content: ${join(rules, "Guide.mdc")}`,
        );
        expect(await readOrNull(join(rules, "guide.mdc"))).toBe(onDisk);
      });
    });
  }

  test("a byte-order mark before the frontmatter keeps the instruction's scope", () => {
    const source = '\uFEFF---\npaths: ["src/**"]\n---\nBody\n';
    expect(splitFrontmatter(source, "x").data).toEqual({ paths: ["src/**"] });
    const instruction = parseInstruction(source, "markdown-instruction", "x");
    expect(instruction.activation).toEqual({ globs: ["src/**"], kind: "glob" });
    expect(projectInstruction(instruction, "agents-md").lost).toEqual([
      { effect: "widening", field: "activation", from: "glob-scoped (src/**)", to: "always-on" },
    ]);
  });

  test("rolling back two marker writes to one edited file restores neither block", async () => {
    const root = await realpath(await mkdtemp(join(tmpdir(), "ai-skills-rollback-twice-")));
    try {
      const project = join(root, "project");
      await mkdir(project, { recursive: true });
      const agents = join(project, "AGENTS.md");
      const intro = "intro\n";
      await writeFile(agents, intro);
      const first = upsertMarkerBlock(intro, "alpha", "Rule A\n");
      const second = upsertMarkerBlock(first, "beta", "Rule B\n");
      const shared = (content: string, expectHash: string) => ({
        op: {
          content: new TextEncoder().encode(content),
          expectHash,
          hash: sha256(content),
          kind: "write-file" as const,
          path: agents,
          shared: true as const,
        },
        origin: { adapter: "gateway", host: "", owner: "" },
        roots: [agents],
      });
      const scope = {
        env: { cwd: project, home: root },
        report: () => {},
        scope: "project" as const,
      };
      await withStateSession(scope, (session) =>
        session.transact({
          kind: "install",
          next: {
            artifactDigest: null,
            fingerprints: { adapters: {}, policy: null },
            plugins: {},
          },
          ops: [shared(first, sha256(intro)), shared(second, sha256(first))],
        }),
      );
      await writeFile(agents, `${second}footer\n`);
      const result = await rollbackGeneration({ ...scope, env: scope.env });
      expect(result.kept).toEqual([]);
      expect(await readFile(agents, "utf8")).toBe(`${intro}footer\n`);
    } finally {
      await rm(root, { force: true, recursive: true });
    }
  });

  test("rollback restores a valid .git/info/exclude containing non-UTF-8 bytes", async () => {
    await withWorld({}, async (world) => {
      const exclude = join(world.repo, ".git", "info", "exclude");
      const original = new Uint8Array([0x23, 0x20, 0xff, 0xfe, 0x0a, 0x66, 0x6f, 0x6f, 0x0a]);
      await mkdir(dirname(exclude), { recursive: true });
      await writeFile(exclude, original);
      await installWith(world, { agents: ["codex"], items: [RULE] });
      const result = await rollbackGeneration({
        env: env(world),
        report: () => {},
        scope: "project",
      });
      expect(result.kept).toEqual([]);
      expect(new Uint8Array(await readFile(exclude))).toEqual(original);
    });
  });

  test("omitted inventory does not retire a recorded shared-file marker block", async () => {
    await withWorld({}, async (world) => {
      const agents = join(world.repo, "AGENTS.md");
      const plan = await ADAPTERS.forHost("codex", "repo-materialize")!.plan({
        env: env(world),
        fs: nodeReadOnlyFs,
        host: "codex",
        kept: {
          description: "",
          pluginId: PLUGIN,
          skills: [],
          version: "1",
        },
        mode: "repo-materialize",
        options: {
          markerBlocks: { [`${agents}#${PLUGIN}`]: "deadbeef" },
        },
        owned: [],
        role: "instruction",
        scope: "project",
      });
      expect(plan.ops).toEqual([]);
      expect(plan.materialize).toBeUndefined();
    });
  });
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

describe("an allowed instruction-only package refreshes under the same policy", () => {
  for (const agent of ["cursor", "codex"]) {
    test(`${agent}: install, age and update need only the instruction role`, async () => {
      await withWorld({}, async (world) => {
        const systemPath = join(world.root, "policy.yaml");
        await writeFile(
          systemPath,
          "apiVersion: ai-skills.dev/policy/v1\nroles: {allow: [instruction]}\n",
        );
        await installWith(world, { agents: [agent], items: [RULE], policy: "system", skills: [] });
        await ageReceipt(world);
        const result = await updateSkills(
          { agents: [], global: false, project: true, skills: [], yes: true },
          {
            lockEnvironment: env(world),
            now: () => new Date("2026-12-16T00:00:00.000Z"),
            policyInputs: {
              cwd: world.repo,
              env: {},
              home: world.home,
              profilePath: world.profile,
              systemPath,
            },
            sourceRoot: null,
            sourceSkills: world.sources,
            warn: () => {},
          },
        );
        expect(result).toEqual({ pruned: [], updated: ["plugin"] });
        const target =
          agent === "cursor"
            ? join(world.repo, ".cursor/rules/conventions.mdc")
            : join(world.repo, "AGENTS.md");
        expect(await readOrNull(target)).not.toBeNull();
      });
    });
  }
});

describe("a refresh is checked against every role the package keeps", () => {
  test("a now-forbidden installed role blocks the refresh", async () => {
    await withWorld({}, async (world) => {
      const systemPath = join(world.root, "policy.yaml");
      const policy = (roles: string) =>
        writeFile(systemPath, `apiVersion: ai-skills.dev/policy/v1\nroles: {allow: [${roles}]}\n`);
      await policy("skill, instruction");
      await installWith(world, { agents: ["cursor"], items: [RULE], policy: "system" });
      await policy("skill");
      await ageReceipt(world);
      const update = updateSkills(
        { agents: [], global: false, project: true, skills: [], yes: true },
        {
          lockEnvironment: env(world),
          policyInputs: {
            cwd: world.repo,
            env: {},
            home: world.home,
            profilePath: world.profile,
            systemPath,
          },
          sourceRoot: null,
          sourceSkills: world.sources,
          warn: () => {},
        },
      );
      await expect(update).rejects.toThrow("policy-blocked: role instruction");
      expect(await readOrNull(join(world.repo, ".cursor/rules/conventions.mdc"))).not.toBeNull();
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

describe("an identical manifest the receipt never recorded stays the user's", () => {
  test("a reinstall does not claim it and uninstall leaves it", async () => {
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
      const bytes = (await readOrNull(manifest))!;
      // The upgrade case: the receipt and lock record predate the Cursor
      // manifest (base 90200d2c never wrote it), which the user had placed
      // with exactly the generated bytes.
      const { dir } = await scopeStateDir("global", env(world));
      const receiptPath = join(dir, "receipt.json");
      const receipt = JSON.parse(await readFile(receiptPath, "utf8"));
      delete receipt.paths[manifest];
      delete receipt.plugins[PLUGIN].agents.cursor.files[".cursor-plugin/plugin.json"];
      await writeFile(receiptPath, JSON.stringify(receipt));

      const notes: string[] = [];
      await installWith(world, { ...native, items: [RULE], warn: (line) => notes.push(line) });
      expect(notes.join("\n")).toContain(`kept ${manifest}`);
      const after = (await readReceipt("global", env(world)))!;
      expect(after.paths[manifest]).toBeUndefined();
      expect(Object.keys(after.plugins[PLUGIN]!.agents.cursor!.files)).not.toContain(
        ".cursor-plugin/plugin.json",
      );
      await removeUser(world);
      expect(await readOrNull(manifest)).toBe(bytes);
    });
  });
});

describe("a legacy lock never makes an identical Cursor manifest the gateway's", () => {
  test("v2 lock migration, reinstall and uninstall leave the user's copy", async () => {
    await withWorld({}, async (world) => {
      await writeCatalog(world);
      const native = { agents: ["cursor"], mode: "native-plugin" as const, scope: "user" as const };
      await installWith(world, { ...native });
      const pluginDir = join(world.home, ".cursor/plugins/local", PLUGIN);
      const manifest = join(pluginDir, ".cursor-plugin/plugin.json");
      // The user's own copy of the Claude manifest, as on base 90200d2c, which
      // wrote only `.claude-plugin/plugin.json` and kept a v2 lock.
      await writeFile(manifest, (await readOrNull(join(pluginDir, ".claude-plugin/plugin.json")))!);
      const { dir } = await scopeStateDir("global", env(world));
      const receipt = (await readReceipt("global", env(world)))!;
      const lock = receiptView(receipt);
      delete lock.plugins[PLUGIN]!.agents.cursor!.files[".cursor-plugin/plugin.json"];
      await writeFile(join(world.home, ".ai-skills/lock.json"), JSON.stringify(lock));
      await rm(join(dir, "receipt.json"));
      expect(await readReceipt("global", env(world))).toBeNull();

      await installWith(world, { ...native, items: [RULE], skills: ["zeta-alpha", "zeta-beta"] });
      const after = (await readReceipt("global", env(world)))!;
      expect(after.paths[manifest]).toBeUndefined();
      expect(Object.keys(after.plugins[PLUGIN]!.agents.cursor!.files)).not.toContain(
        ".cursor-plugin/plugin.json",
      );
      await removeUser(world);
      expect(await readOrNull(manifest)).not.toBeNull();
    });
  });

  test("ownedPluginTreeFiles owns only the manifests a delivery created", () => {
    const files = {
      ".claude-plugin/plugin.json": "a",
      ".cursor-plugin/plugin.json": "b",
      "skills/lint/SKILL.md": "c",
    };
    expect(ownedPluginTreeFiles(files, ["lint"])).toEqual({
      ".claude-plugin/plugin.json": "a",
      "skills/lint/SKILL.md": "c",
    });
    expect(
      ownedPluginTreeFiles(
        files,
        ["lint"],
        [".claude-plugin/plugin.json", ".cursor-plugin/plugin.json"],
      ),
    ).toEqual(files);
  });
});

describe("an unreadable shared file stops an update instead of dropping ownership", () => {
  test("invalid UTF-8 around an intact block fails the update, then removal still works", async () => {
    await withWorld({}, async (world) => {
      await installWith(world, { agents: ["codex"], items: [RULE], skills: [] });
      const agents = join(world.repo, "AGENTS.md");
      const original = await readFile(agents);
      await writeFile(agents, Buffer.concat([original, Buffer.from([0xff])]));
      await expect(updateIn(world)).rejects.toThrow("not valid UTF-8");
      await writeFile(agents, original);
      expect(await removeFrom(world)).toEqual(["plugin"]);
      expect(await readOrNull(agents)).toBeNull();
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
