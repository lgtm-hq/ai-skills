import { afterEach, beforeEach, expect, test } from "bun:test";
import { execFileSync, spawnSync } from "node:child_process";
import {
  mkdir,
  mkdtemp,
  readFile,
  readdir,
  realpath,
  rm,
  symlink,
  writeFile,
} from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";

import { sha256 } from "../lib/adapters/fs.ts";
import { removeSkills } from "../lib/gateway-commands.ts";
import { migrateV2, planMigration } from "../lib/journal/migrate-v2.ts";
import { readReceipt, stateRoot } from "../lib/journal/receipts.ts";
import { recoverState } from "../lib/journal/recover.ts";
import { rollbackGeneration } from "../lib/journal/rollback.ts";
import { getLockfilePath } from "../lib/lockfile.ts";
import type { AgentInstall } from "../lib/lockfile.ts";
import { PACKAGE_ROOT } from "../lib/paths.ts";

let home: string;
beforeEach(async () => {
  home = await realpath(await mkdtemp(join(tmpdir(), "gateway-migration-")));
});
afterEach(async () => {
  await rm(home, { force: true, recursive: true });
});

async function put(path: string, content: string) {
  await mkdir(dirname(path), { recursive: true });
  await writeFile(path, content);
}

async function seed(agents: Record<string, AgentInstall>, cwd?: string) {
  const scope = cwd ? "project" : "global";
  const path = getLockfilePath(scope, { home, cwd });
  const plugin = {
    installedAt: "2026-01-01",
    repo: "example/catalog",
    version: "1.0",
    sha: "abc",
    vendor: "example",
    projector: "explode",
    agents,
  };
  await put(
    path,
    JSON.stringify({
      version: 2,
      scope,
      gatewayVersion: "0.33.0",
      plugins: { tools: plugin },
    }),
  );
  return path;
}

const files = { "demo/SKILL.md": sha256("old") };
const cli = { root: "cli:claude-code", files: {}, projector: "native" } as const;

async function copyFixture() {
  const root = join(home, ".codex/skills");
  await put(join(root, "demo/SKILL.md"), "edited");
  const orphan = join(home, ".agents/skills/demo/SKILL.md");
  await put(orphan, "old");
  const lock = await seed({ codex: { root, files } });
  return { root, orphan, lock };
}

test("copy import, non-owned data, dry run, idempotence and rollback", async () => {
  const { root, orphan, lock } = await copyFixture();
  const extra = join(dirname(orphan), "extra");
  const doctor = join(home, ".ai-skills/doctor.json");
  await put(extra, "local");
  await put(doctor, "{}");
  const plan = await planMigration("global", { home });
  for (const text of ["modified", extra, doctor]) expect(plan?.lines.join("\n")).toContain(text);
  expect((await readdir(dirname(lock))).sort()).toEqual(["doctor.json", "lock.json"].sort());
  expect(await readFile(orphan, "utf8")).toBe("old");
  const before = await readFile(lock);
  expect(await migrateV2("global", { home })).toEqual(plan!.lines);
  const receipt = await readReceipt("global", { home });
  expect(receipt?.plugins.tools).toMatchObject({
    origin: "legacy:example/catalog@abc",
    version: "1.0",
    agents: { codex: { root, mode: "user-explode", scope: "user", files } },
  });
  expect(receipt?.paths[join(root, "demo/SKILL.md")]).toEqual({
    hash: sha256("old"),
    previousHash: sha256("old"),
    owner: "tools",
  });
  expect(await Bun.file(orphan).exists()).toBeFalse();
  expect(await readFile(join(root, "demo/SKILL.md"), "utf8")).toBe("edited");
  expect(await readFile(extra, "utf8")).toBe("local");
  expect(await readFile(doctor, "utf8")).toBe("{}");
  expect(await readFile(lock + ".v2.migrated")).toEqual(before);
  expect(await migrateV2("global", { home })).toBeNull();
  await rollbackGeneration({ scope: "global", env: { home } });
  expect(await readReceipt("global", { home })).toBeNull();
  expect(await readFile(lock)).toEqual(before);
  expect(await readFile(orphan, "utf8")).toBe("old");
});

test("mixed linked explode and Cursor tree import keeps active store and edited sidecars", async () => {
  const root = join(home, ".codex/skills");
  const tree = join(home, ".cursor/plugins/local/tools");
  const store = join(home, ".agents/skills/demo");
  await put(join(store, "SKILL.md"), "old");
  await mkdir(root, { recursive: true });
  await symlink(store, join(root, "demo"));
  for (const suffix of ["", ".bak", ".staging"]) {
    await put(join(tree + suffix, "plugin.json"), suffix === ".bak" ? "edited" : "old");
  }
  await put(join(tree + ".staging", "extra"), "local");
  await seed({
    codex: { root, files },
    cursor: {
      root: tree,
      projector: "native",
      files: { "plugin.json": sha256("old") },
    },
  });
  const lines = await migrateV2("global", { home });
  for (const text of ["modified", "extra"]) expect(lines?.join("\n")).toContain(text);
  const receipt = await readReceipt("global", { home });
  expect(receipt?.plugins.tools?.agents.cursor?.mode).toBe("native-plugin");
  expect(receipt?.paths[join(store, "SKILL.md")]?.hash).toBe(sha256("old"));
  expect(await readFile(join(root, "demo/SKILL.md"), "utf8")).toBe("old");
  expect(await readFile(join(tree + ".bak", "plugin.json"), "utf8")).toBe("edited");
  expect(await Bun.file(join(tree + ".staging", "plugin.json")).exists()).toBeFalse();
  expect(await readFile(join(tree + ".staging", "extra"), "utf8")).toBe("local");
});

for (const tracked of [true, false]) {
  test(`project migration classifies tracked=${tracked} and respects the index`, async () => {
    const cwd = join(home, "repo");
    const root = join(cwd, ".codex/skills");
    await put(join(root, "demo/SKILL.md"), "old");
    const lock = await seed({ codex: { root, files } }, cwd);
    execFileSync("git", ["init", "-q"], { cwd });
    if (tracked) execFileSync("git", ["add", "."], { cwd });
    const output = tracked ? "committed" : "excluded";
    expect((await migrateV2("project", { home, cwd }))?.join("\n")).toContain(output);
    const receipt = await readReceipt("project", { home, cwd });
    expect(receipt?.plugins.tools?.agents.codex).toMatchObject({
      scope: "project",
      mode: "repo-materialize",
      output,
    });
    expect(await Bun.file(lock).exists()).toBe(tracked);
    expect(await planMigration("project", { home, cwd })).toBeNull();
  });
}

test("two project receipts share one user CLI registration until the last removal", async () => {
  const projects = [join(home, "a"), join(home, "b")];
  const calls: string[][] = [];
  for (const cwd of projects) {
    await seed({ "claude-code": cli }, cwd);
    await migrateV2("project", { home, cwd });
    const receipt = await readReceipt("project", { home, cwd });
    const install = receipt?.plugins.tools?.agents["claude-code"];
    expect(install).toMatchObject({ hostScope: "user", mode: "native-plugin" });
    expect(await readdir(join(stateRoot({ home }), "host-installs"))).toEqual([
      install!.hostInstall + ".json",
    ]);
  }
  for (const [index, cwd] of projects.entries()) {
    await removeSkills(
      { agents: [], global: false, project: true, skills: ["tools"], yes: true },
      {
        lockEnvironment: { home, cwd },
        exec: async (_, args) => {
          calls.push(args);
          return { status: 0, stdout: "", stderr: "" };
        },
      },
    );
    expect(calls).toHaveLength(index);
    expect(await readdir(join(stateRoot({ home }), "host-installs"))).toHaveLength(1 - index);
  }
  expect(calls[0]).toContain("uninstall");
});

test("project registrations keep their marketplace and are released independently", async () => {
  const calls: string[][] = [];
  const projects = [join(home, "a"), join(home, "b")];
  const target = { hostScope: "project", marketplace: "custom" } as const;
  const records = join(stateRoot({ home }), "host-installs");
  for (const cwd of projects) {
    await seed({ "claude-code": { ...cli, ...target } }, cwd);
    const lines = await migrateV2("project", { home, cwd });
    expect(lines?.join("\n")).toContain("host scope project");
    const receipt = await readReceipt("project", { home, cwd });
    expect(receipt?.plugins.tools?.agents["claude-code"]).toMatchObject(target);
  }
  expect(await readdir(records)).toHaveLength(2);
  for (const cwd of projects) {
    await removeSkills(
      { agents: [], global: false, project: true, skills: ["tools"], yes: true },
      {
        lockEnvironment: { home, cwd },
        exec: async (command, args, options) => {
          expect(options?.cwd).toBe(cwd);
          calls.push([command, ...args]);
          return { status: 0, stdout: "", stderr: "" };
        },
      },
    );
    expect(calls.at(-1)).toEqual([
      "claude",
      "plugin",
      "uninstall",
      "tools@custom",
      "--scope",
      "project",
    ]);
  }
  expect(calls).toHaveLength(2);
  expect(await readdir(records)).toEqual([]);
});

test("reject path traversal and forged roots but keep externally linked skills", async () => {
  const { root, orphan, lock } = await copyFixture();
  for (const agent of [
    { root: home, files },
    { root, files: { "../bad": sha256("old") } },
  ]) {
    await seed({ codex: agent });
    await expect(planMigration("global", { home })).rejects.toThrow(lock);
  }
  await seed({ codex: { root, files } });
  await rm(join(root, "demo"), { recursive: true });
  await symlink(home, join(root, "demo"));
  const plan = await planMigration("global", { home });
  expect(plan?.lines).toContain(`kept\tlinked\t${join(root, "demo")}`);
  expect(plan?.next.plugins).toEqual({});
  expect(plan?.ops.some(({ op }) => "path" in op && op.path === orphan)).toBeFalse();
  expect(await readFile(orphan, "utf8")).toBe("old");
});

test("store cleanup cannot rule out a consumer under a linked host root", async () => {
  const { orphan } = await copyFixture();
  const root = join(home, ".cursor/skills");
  await mkdir(dirname(root), { recursive: true });
  await symlink(join(home, ".agents/skills"), root);
  expect(await migrateV2("global", { home })).toContain(`kept\tlinked\t${root}`);
  expect(await readFile(orphan, "utf8")).toBe("old");
});

test("v1 is ignored and malformed v2 reports its path", async () => {
  const path = getLockfilePath("global", { home });
  await put(path, '{"version":1}');
  expect(await planMigration("global", { home })).toBeNull();
  for (const body of ['{"version":2}', "{"]) {
    await put(path, body);
    await expect(planMigration("global", { home })).rejects.toThrow(path);
  }
});

for (const phase of ["duringOp", "afterOp"]) {
  test(`process death at each ${phase} converges to a complete migration or original lock`, async () => {
    const { orphan, lock } = await copyFixture();
    const before = await readFile(lock);
    const plan = await planMigration("global", { home });
    for (const index of plan!.ops.keys()) {
      const result = spawnSync(process.execPath, [
        join(PACKAGE_ROOT, "test/fixtures/migrate-child.ts"),
        home,
        phase,
        String(index),
      ]);
      expect(result.signal).toBe("SIGKILL");
      await recoverState({ home });
      if (await readReceipt("global", { home })) {
        expect(await Bun.file(orphan).exists()).toBeFalse();
        expect(await readFile(lock + ".v2.migrated")).toEqual(before);
        await rollbackGeneration({ scope: "global", env: { home } });
      }
      expect(await readFile(lock)).toEqual(before);
      expect(await readFile(orphan, "utf8")).toBe("old");
      expect(await Bun.file(lock + ".v2.migrated").exists()).toBeFalse();
    }
  }, 30000);
}

test("the launcher gates other commands and previews without creating state", async () => {
  const { lock, orphan } = await copyFixture();
  const run = (...args: string[]) =>
    spawnSync(
      process.execPath,
      [
        "-e",
        'import {handleMigration} from "./lib/migration.ts"; await handleMigration(process.argv.slice(1));',
        ...args,
      ],
      {
        cwd: PACKAGE_ROOT,
        encoding: "utf8",
        env: { ...process.env, HOME: home, AI_SKILLS_STATE_DIR: "" },
      },
    );
  for (const command of ["list", "remove", "install", "doctor", "rollback"]) {
    expect(run(command, "--global").stderr).toContain(`run "sk update" to migrate ${lock}`);
  }
  expect(run("install", "--dry-run", "--global").stdout).toContain(orphan);
  expect(run("update", "--dry-run", "--global").stdout).toContain(orphan);
  expect(await readdir(dirname(lock))).toEqual(["lock.json"]);
  expect(run("update", "--global").status).toBe(0);
  expect(await readReceipt("global", { home })).not.toBeNull();
  expect(run("rollback", "--global").status).toBe(0);
  expect(await Bun.file(lock).exists()).toBeTrue();
});

test("a concurrent edit to the moved file survives compensation", async () => {
  const { orphan, lock } = await copyFixture();
  const original = await readFile(lock);
  await expect(
    migrateV2(
      "global",
      { home },
      {
        duringOp: async (index) => {
          if (index !== 0) return;
          const moved = (await readdir(dirname(orphan))).find((name) => name.endsWith(".rm"));
          expect(moved).toBeDefined();
          await writeFile(join(dirname(orphan), moved!), "edited during cleanup");
        },
      },
    ),
  ).rejects.toThrow("changed content");
  expect(await readFile(orphan, "utf8")).toBe("edited during cleanup");
  expect(await readFile(lock)).toEqual(original);
  expect(await readReceipt("global", { home })).toBeNull();
});

test("refuses occupied backup and symlinks in the state and cleanup directories", async () => {
  const { lock, orphan } = await copyFixture();
  const backup = lock + ".v2.migrated";
  await put(backup, "personal");
  await expect(migrateV2("global", { home })).rejects.toThrow(backup);
  expect(await readFile(backup, "utf8")).toBe("personal");
  await rm(backup);
  const external = join(home, "elsewhere");
  await mkdir(external);
  const user = join(stateRoot({ home }), "user");
  await symlink(external, user);
  await expect(migrateV2("global", { home })).rejects.toThrow("symlink");
  await rm(user);
  const store = join(home, ".agents/skills");
  await rm(store, { recursive: true });
  await symlink(external, store);
  await expect(migrateV2("global", { home })).rejects.toThrow("symlink");
  await rm(store);
  await put(orphan, "old");
  const tree = join(home, ".cursor/plugins/local/tools");
  await mkdir(dirname(tree), { recursive: true });
  await symlink(external, tree + ".bak");
  await seed({
    cursor: { root: tree, projector: "native", files: { "plugin.json": sha256("old") } },
  });
  await expect(migrateV2("global", { home })).rejects.toThrow("symlink");
  expect(await readdir(external)).toEqual([]);
  expect(await readFile(orphan, "utf8")).toBe("old");
});

test("an interrupted lock archive gates other commands until update recovers it", async () => {
  const { lock } = await copyFixture();
  const plan = await planMigration("global", { home });
  const crash = spawnSync(process.execPath, [
    join(PACKAGE_ROOT, "test/fixtures/migrate-child.ts"),
    home,
    "afterOp",
    String(plan!.ops.length - 1),
  ]);
  expect(crash.signal).toBe("SIGKILL");
  expect(await Bun.file(lock).exists()).toBeFalse();
  const run = (...args: string[]) =>
    spawnSync(
      process.execPath,
      [
        "-e",
        'import {handleMigration} from "./lib/migration.ts"; await handleMigration(process.argv.slice(1));',
        ...args,
      ],
      {
        cwd: PACKAGE_ROOT,
        encoding: "utf8",
        env: { ...process.env, HOME: home, AI_SKILLS_STATE_DIR: "" },
      },
    );
  expect(run("list").stderr).toContain('run "sk update"');
  expect(run("install", "--dry-run").stderr).toContain('run "sk update"');
  expect(await readReceipt("global", { home })).toBeNull();
  expect(run("update").status).toBe(0);
  expect(await readReceipt("global", { home })).not.toBeNull();
});
