import { removeFrom } from "./fixtures/repo-world.ts";
import { expect, test } from "bun:test";
import { execFileSync } from "node:child_process";
import { recoverState } from "../lib/journal/recover.ts";
import { rollbackGeneration } from "../lib/journal/rollback.ts";
import { mkdir, readFile, writeFile, readdir, stat } from "node:fs/promises";
import { join, dirname } from "node:path";
import { sha256 } from "../lib/adapters/fs.ts";
import { readReceipt, scopeStateDir, stateRoot } from "../lib/journal/receipts.ts";
import { installWith, withWorld, removeUser, writeCatalog, PLUGIN } from "./fixtures/role-world.ts";
import type { KeptItem } from "../lib/adapters/types.ts";
import { classifyLaunchers } from "../lib/trust/launchers.ts";
import { CHECKOUT_ROOT } from "../lib/paths.ts";

const base = JSON.parse(
  await readFile(join(CHECKOUT_ROOT, "tests/fixtures/artifacts/golden/index.json"), "utf8"),
);
async function fixture(root: string, hook = false, blocking = false) {
  const role = hook ? "lifecycle" : "integration";
  const id = `fixture/${PLUGIN}:${role}/test`;
  const source = join(root, role);
  await mkdir(source);
  const command = hook ? ["bash", "${CAPABILITY_ROOT}/start.sh"] : ["example-cli", "run"];
  const data = hook
    ? { event: "session-start", command, timeoutSeconds: 10, blocking }
    : { server: "example", command, transport: "stdio" };
  const files: Record<string, string> = { "config.json": JSON.stringify(data) };
  if (hook) files["start.sh"] = "exit 99\n";
  for (const [name, content] of Object.entries(files)) await writeFile(join(source, name), content);
  const digest =
    "sha256:" +
    sha256(
      JSON.stringify(Object.entries(files).map(([name, value]) => [name, sha256(value), 0o644])),
    );
  const record = base.packages[0].capabilities[0];
  const origin = record.lineage[0].lineage[0].origin;
  const surface = {
    commands: [command],
    events: hook ? ["session-start"] : [],
    endpoints: [],
    secrets: [],
  };
  const cap = {
    ...record,
    role,
    id,
    origin,
    treeDigest: digest,
    dialect: hook ? "claude-code-hooks" : "mcp",
    executionSurface: data,
    execSurface: { ...surface, launchers: classifyLaunchers(surface.commands) },
  };
  const index = { ...base, packages: [{ ...base.packages[0], capabilities: [cap] }] };
  const item: KeptItem = { id, role, source, name: "test", index };
  const grant = { capability: id, digest, origin, ...surface };
  return { item, grant };
}

test.each([
  ["claude-code", ".claude.json", ".claude/settings.json"],
  ["codex", ".codex/config.toml", null],
  ["cursor", ".cursor/mcp.json", ".cursor/hooks.json"],
] as const)("guard and round trip %s config", async (host, server, hook) => {
  await withWorld({}, async (world) => {
    const items = [await fixture(world.root)];
    if (hook) items.push(await fixture(world.root, true));
    const path = join(world.home, server);
    await mkdir(dirname(path), { recursive: true });
    const foreign =
      host === "codex"
        ? '# comment\nmodel = "x" # keep\n'
        : '{ "mcpServers": { "other" : { "command":"x"} } }\n';
    await writeFile(path, foreign);
    const call = { agents: [host], items: items.map((x) => x.item), scope: "user" as const };
    await expect(installWith(world, call)).rejects.toThrow("policy-blocked");
    expect(await readFile(path, "utf8")).toBe(foreign);
    await mkdir(dirname(world.profile), { recursive: true });
    await writeFile(
      world.profile,
      JSON.stringify({
        apiVersion: "ai-skills.dev/selection/v1",
        policy: {
          apiVersion: "ai-skills.dev/policy/v1",
          trust: { grants: items.map((x) => x.grant) },
        },
      }),
    );
    await installWith(world, call);
    const receipt = await readReceipt("global", { cwd: world.repo, home: world.home });
    expect(
      Object.values(receipt!.configKeys)
        .map((entry) => entry.claim?.owner)
        .sort(),
    ).toEqual(items.map((x) => x.item.id).sort());
    expect(await readFile(path, "utf8")).toContain("example-cli");
    if (hook) expect(await readFile(join(world.home, hook), "utf8")).toContain("start.sh");
    await removeUser(world);
    expect(await readFile(path, "utf8")).toBe(foreign);
  });
});

test("Cursor native plugin contains only granted registrations", async () => {
  await withWorld({}, async (world) => {
    await writeCatalog(world);
    const items = [await fixture(world.root), await fixture(world.root, true)];
    await mkdir(dirname(world.profile), { recursive: true });
    await writeFile(
      world.profile,
      JSON.stringify({
        apiVersion: "ai-skills.dev/selection/v1",
        policy: {
          apiVersion: "ai-skills.dev/policy/v1",
          trust: { grants: items.map((x) => x.grant) },
        },
      }),
    );
    const call = {
      agents: ["cursor"],
      items: items.map((x) => x.item),
      scope: "user" as const,
      mode: "native-plugin" as const,
    };
    await installWith(world, call);
    await installWith(world, { ...call, items: [] });
    const receipt = await readReceipt("global", { cwd: world.repo, home: world.home });
    expect(Object.values(receipt!.configKeys).filter((entry) => entry.claim)).toHaveLength(0);
    await installWith(world, call);
    const root = join(world.home, ".cursor/plugins/local", PLUGIN);
    expect(await readFile(join(root, "hooks/hooks.json"), "utf8")).toContain("sessionStart");
    expect(await readFile(join(root, "mcp.json"), "utf8")).toContain("example-cli");
    await removeUser(world);
    await expect(readFile(join(root, "mcp.json"))).rejects.toThrow("ENOENT");
    await expect(readFile(join(root, "hooks/hooks.json"))).rejects.toThrow("ENOENT");
  });
});

test.each([
  ["claude-code", ".mcp.json"],
  ["cursor", ".cursor/mcp.json"],
] as const)("project %s preserves unrelated settings", async (host, name) => {
  await withWorld({}, async (world) => {
    const { item, grant } = await fixture(world.root);
    await mkdir(dirname(world.profile), { recursive: true });
    await writeFile(
      world.profile,
      JSON.stringify({
        apiVersion: "ai-skills.dev/selection/v1",
        policy: { apiVersion: "ai-skills.dev/policy/v1", trust: { grants: [grant] } },
      }),
    );
    const file = join(world.repo, name);
    await mkdir(dirname(file), { recursive: true });
    const before = '{ "mcpServers": { "example": {"command":"other"} } }';
    await writeFile(file, before);
    const call = { agents: [host], items: [item] };
    await expect(installWith(world, call)).rejects.toThrow("overrides");
    await writeFile(
      join(world.repo, "ai-skills.yaml"),
      JSON.stringify({
        apiVersion: "ai-skills.dev/v1",
        overrides: {
          config: [
            {
              target: { host, kind: "mcp-server", key: "example" },
              capability: item.id,
              resolution: "rename",
              alias: "renamed",
            },
          ],
        },
      }),
    );
    await installWith(world, call);
    expect(JSON.parse(await readFile(file, "utf8")).mcpServers.renamed.command).toBe("example-cli");
    await removeFrom(world);
    expect(await readFile(file, "utf8")).toBe(before);
  });
});

test("a lossy hook does not block unrelated granted registrations", async () => {
  await withWorld({}, async (world) => {
    const items = [await fixture(world.root), await fixture(world.root, true, true)];
    await mkdir(dirname(world.profile), { recursive: true });
    await writeFile(
      world.profile,
      JSON.stringify({
        apiVersion: "ai-skills.dev/selection/v1",
        policy: {
          apiVersion: "ai-skills.dev/policy/v1",
          trust: { grants: items.map((x) => x.grant) },
        },
      }),
    );
    const notes: string[] = [];
    await installWith(world, {
      agents: ["cursor"],
      items: items.map((x) => x.item),
      scope: "user",
      warn: (message) => notes.push(message),
    });
    expect(notes.join(" ")).toContain("partial: cannot preserve blocking");
    expect(await readFile(join(world.home, ".cursor/mcp.json"), "utf8")).toContain("example-cli");
    await expect(readFile(join(world.home, ".cursor/hooks.json"))).rejects.toThrow("ENOENT");
  });
});

const secret = "token-private-123456789";

async function checkPrivate(dir: string) {
  for (const name of ["", ...(await readdir(dir, { recursive: true }))]) {
    const path = join(dir, name);
    const info = await stat(path);
    if (process.platform !== "win32") {
      expect(info.mode & 0o777).toBe(info.isDirectory() ? 0o700 : 0o600);
    }
    if (info.isFile()) expect(await readFile(path, "utf8")).not.toContain(secret);
  }
}

// Independently project the fixture server through the Python delivery editor.
function engineJournal(host: string, file: string, original: string) {
  const python = join(
    CHECKOUT_ROOT,
    ".venv",
    process.platform === "win32" ? "Scripts/python.exe" : "bin/python",
  );
  return JSON.parse(
    execFileSync(
      python,
      [
        "-I",
        "-B",
        "-c",
        `
import json, sys
sys.path.insert(0, sys.argv[1])
from ai_skills_engine.install.config_keys import Config
from ai_skills_engine.install.executable import project
from pathlib import Path
key, value = project(sys.argv[2], {"server":"example","command":["example-cli","run"],"transport":"stdio"}, Path("."))
edit = Config(sys.argv[3], sys.stdin.buffer.read(), [])
edit.put(host=sys.argv[2], package="zeta-alpha", owner="fixture/zeta-alpha:integration/test",
         key=key, value=value, hook=False, rules=[])
print(json.dumps(edit.journal(0o600)))
`,
        join(CHECKOUT_ROOT, "src"),
        host,
        file,
      ],
      { input: original, encoding: "utf8" },
    ),
  );
}

test.each([
  ["claude-code", ".claude.json", "user"],
  ["cursor", ".cursor/mcp.json", "user"],
  ["codex", ".codex/config.toml", "user"],
  ["claude-code", ".mcp.json", "project"],
] as const)(
  "private config undo for %s %s",
  async (host, name, scope) => {
    await withWorld({}, async (world) => {
      const { item, grant } = await fixture(world.root);
      await mkdir(dirname(world.profile), { recursive: true });
      await writeFile(
        world.profile,
        JSON.stringify({
          apiVersion: "ai-skills.dev/selection/v1",
          policy: { apiVersion: "ai-skills.dev/policy/v1", trust: { grants: [grant] } },
        }),
      );
      const env = { home: world.home, cwd: world.repo };
      const stateScope = scope === "user" ? "global" : "project";
      const file = join(scope === "user" ? world.home : world.repo, name);
      const original =
        host === "codex"
          ? `account = "${secret}"\nnumStartups = 42\n`
          : JSON.stringify({ account: secret, numStartups: 42 });
      await mkdir(dirname(file), { recursive: true });
      await writeFile(file, original, { mode: 0o600 });
      const call = { agents: [host], items: [item], scope };
      const child = Bun.spawnSync(
        [
          process.execPath,
          join(import.meta.dir, "fixtures/config-child.ts"),
          JSON.stringify({ world, call, file }),
        ],
        { env: { ...process.env, HOME: world.home, AI_SKILLS_STATE_DIR: stateRoot(env) } },
      );
      expect(child.success).toBe(false);
      const installed = await readFile(file, "utf8");
      expect(installed).toContain("example-cli");
      await checkPrivate(stateRoot(env));
      await writeFile(file, installed.replace("42", "43"));
      expect((await recoverState(env)).join(" ")).toContain("compensated");
      const changed = original.replace("42", "43");
      expect(await readFile(file, "utf8")).toBe(changed);
      await installWith(world, call);
      const { dir } = await scopeStateDir(stateScope, env);
      const intent = JSON.parse(await readFile(join(dir, "generations/1/intent.json"), "utf8"));
      const entry = intent.ops.find(({ op }: { op: { path: string } }) => op.path === file);
      if (process.platform !== "win32")
        expect(entry.op.config).toEqual(engineJournal(host, file, changed));
      await checkPrivate(stateRoot(env));
      await writeFile(file, (await readFile(file, "utf8")).replace("43", "44"));
      const rollback = () => rollbackGeneration({ scope: stateScope, env });
      expect((await rollback()).kept).toEqual([]);
      expect(await readFile(file, "utf8")).toBe(original.replace("42", "44"));
      await installWith(world, call);
      await writeFile(file, (await readFile(file, "utf8")).replace("example-cli", "my-cli"));
      const paths = Object.keys((await readReceipt(stateScope, env))!.paths);
      const payload = paths.find(
        (path) => path.endsWith("config.json") && path.includes("executables"),
      );
      expect(payload).toBeDefined();
      expect((await rollback()).kept.join(" ")).toContain("config drift");
      await expect(stat(payload!)).rejects.toThrow("ENOENT");
      expect(await readFile(file, "utf8")).toContain("my-cli");
      expect(Object.keys((await readReceipt(stateScope, env))?.configKeys ?? {})).toEqual([]);
      await checkPrivate(stateRoot(env));
      await writeFile(file, changed);
      await installWith(world, call);
      if (scope === "user") await removeUser(world);
      else await removeFrom(world);
      expect(await readFile(file, "utf8")).toBe(changed);
      await checkPrivate(stateRoot(env));
      await rollback();
      expect(await readFile(file, "utf8")).toContain("example-cli");
    });
  },
  30000,
);
