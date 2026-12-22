import { removeFrom } from "./fixtures/repo-world.ts";
import { expect, test } from "bun:test";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { join, dirname } from "node:path";
import { sha256 } from "../lib/adapters/fs.ts";
import { readReceipt } from "../lib/journal/receipts.ts";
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
