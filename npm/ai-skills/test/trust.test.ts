import { expect, spyOn, test } from "bun:test";
import * as childProcess from "node:child_process";
import { exec, spawn } from "node:child_process";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { loadPolicy } from "../lib/policy/load.ts";
import { checkCatalogPackage, planExecutables } from "../lib/policy/evaluate.ts";
import { mergePolicy } from "../lib/policy/merge.ts";
import { parsePolicy } from "../lib/policy/schema.ts";
import { PROFILE_API_VERSION } from "../lib/profile.ts";
import type { Grant } from "../lib/trust/grants.ts";

const base = await Bun.file(
  join(import.meta.dir, "../../../tests/fixtures/artifacts/golden/index.json"),
).json();
const golden = await Bun.file(
  join(import.meta.dir, "../../../tests/fixtures/trust/golden.json"),
).json();
const mcpSequence = await Bun.file(
  join(import.meta.dir, "../../../tests/fixtures/trust/frontmatter-mcp-sequence.json"),
).json();
const mcpCollision = await Bun.file(
  join(import.meta.dir, "../../../tests/fixtures/trust/frontmatter-mcp-collision.json"),
).json();
const mixedHooks = await Bun.file(
  join(import.meta.dir, "../../../tests/fixtures/trust/frontmatter-mixed-hooks.json"),
).json();
const record = base.packages[0].capabilities[0];
const origin = record.lineage[0].lineage[0].origin;
const digest = record.treeDigest;
const id = "fixture/tools:integration/integration";
const { commands, endpoints, events, secrets } = golden.integration;
const grant: Grant = { capability: id, origin, digest, commands, endpoints, events, secrets };
const apiVersion = "ai-skills.dev/policy/v1";

function catalog(changes: Record<string, unknown> = {}) {
  const item = {
    ...record,
    id,
    origin,
    role: "integration",
    dialect: "mcp",
    execSurface: golden.integration,
    ...changes,
  };
  return { ...base, packages: [{ ...base.packages[0], capabilities: [item] }] };
}

function decide(grants: Grant[], restriction = {}, index: unknown = catalog()) {
  const policy = mergePolicy([
    { path: "org", document: parsePolicy({ apiVersion, ...restriction }, "org") },
    { path: "profile", document: parsePolicy({ apiVersion, trust: { grants } }, "profile") },
  ]);
  return planExecutables(policy, index)[0];
}

test("one complete grant covers a subset regardless of order or additional entries", () => {
  expect(decide([{ ...grant, commands: [["extra"], ...[...commands].reverse()] }])).toEqual({
    id,
    state: "granted",
  });
  expect(
    decide([
      { ...grant, secrets: [] },
      { ...grant, commands: [] },
    ]),
  ).toMatchObject({ state: "policy-blocked", reason: "trust-new-surface" });
});

test.each([
  ["trust-missing", []],
  ["trust-missing", [{ ...grant, capability: "fixture/tools:integration/other" }]],
  ["trust-origin-changed", [{ ...grant, origin: "github.com/other/project" }]],
  ["trust-digest-changed", [{ ...grant, digest: "sha256:" + "1".repeat(64) }]],
] as const)("refuses %s", (reason, approvals) => {
  expect(decide([...approvals])).toMatchObject({ state: "policy-blocked", reason, grant });
});

test.each(["commands", "endpoints", "events", "secrets"])("requires exact %s", (field) => {
  const added = field === "commands" ? ["bunx", "tool", "--extra"] : "NEW";
  const execSurface = { ...golden.integration, [field]: [...golden.integration[field], added] };
  expect(decide([grant], {}, catalog({ execSurface }))).toMatchObject({
    state: "policy-blocked",
    reason: "trust-new-surface",
    delta: { [field]: [added] },
  });
});

test("shell text is opaque, including each space, and cannot bypass a pin requirement", () => {
  const capability = "fixture/tools:lifecycle/hook";
  const index = catalog({
    id: capability,
    role: "lifecycle",
    dialect: "claude-code-hooks",
    execSurface: golden.lifecycle,
  });
  const approval = {
    capability,
    origin,
    digest,
    commands: golden.lifecycle.commands,
    events: golden.lifecycle.events,
  };
  expect(decide([approval], {}, index)?.state).toBe("granted");
  expect(
    decide([{ ...approval, commands: [["sh", "-c", "echo 'a b' && run"]] }], {}, index),
  ).toMatchObject({ reason: "trust-new-surface" });
  expect(decide([approval], { trust: { forbidUnpinnedLaunchers: true } }, index)).toMatchObject({
    reason: "unpinned-launcher",
  });
});

test.each([
  { vendors: { deny: ["github.com/fixture/*"] } },
  { vendors: { allow: [] } },
  { roles: { allow: ["skill"] } },
  { trust: "forbid" },
])("organization restriction wins over a grant %j", (rule) => {
  expect(decide([grant], rule)).toEqual({ id, state: "policy-blocked", reason: "trust-forbidden" });
});

test("unknown schemas, absent surfaces and legacy executable requests fail closed", () => {
  for (const index of [
    { ...catalog(), artifactFormat: 2 },
    catalog({ execSurface: undefined }),
    catalog({ execSurface: { ...golden.integration, unknown: true } }),
  ]) {
    expect(() => decide([grant], {}, index)).toThrow("policy-blocked");
  }
  expect(() => checkCatalogPackage(mergePolicy([]), origin, ["integration"])).toThrow(
    "policy-blocked",
  );
});

test("local plan reads artifact metadata and all consumer sources without subprocesses", async () => {
  const root = await mkdtemp(join(tmpdir(), "trust-"));
  const profile = join(root, "selection.yaml");
  const org = join(root, "org.yaml");
  const fail = () => {
    throw new Error("plan must not spawn");
  };
  const spies = [
    spyOn(childProcess, "spawn").mockImplementation(fail),
    spyOn(childProcess, "exec").mockImplementation(Object.assign(fail, { __promisify__: fail })),
    spyOn(childProcess, "spawnSync").mockImplementation(fail),
    spyOn(childProcess, "execSync").mockImplementation(fail),
    spyOn(Bun, "spawn").mockImplementation(fail),
    spyOn(Bun, "spawnSync").mockImplementation(fail),
  ];
  try {
    expect(spawn).toBe(childProcess.spawn);
    expect(exec).toBe(childProcess.exec);
    expect(() => spawn("process-guard")).toThrow("plan must not spawn");
    expect(() => exec("process-guard")).toThrow("plan must not spawn");
    for (const spy of spies) spy.mockClear();
    const env = { AI_SKILLS_POLICY: org };
    for (const source of ["none", "repo", "profile", "org"]) {
      const rule = { apiVersion, trust: { grants: [grant] } };
      await writeFile(org, JSON.stringify(source === "org" ? rule : { apiVersion }));
      await writeFile(
        join(root, "ai-skills.yaml"),
        JSON.stringify({ policy: source === "repo" ? rule : {} }),
      );
      await writeFile(
        profile,
        JSON.stringify({
          apiVersion: PROFILE_API_VERSION,
          policy: source === "profile" ? rule : undefined,
        }),
      );
      const policy = await loadPolicy({
        env,
        systemPath: join(root, "system"),
        profilePath: profile,
        cwd: root,
      });
      const decision = planExecutables(policy, catalog())[0];
      if (source === "none") {
        expect(decision).toMatchObject({ state: "policy-blocked", grant, delta: { commands } });
      } else expect(decision?.state).toBe("granted");
    }
    for (const spy of spies) expect(spy).not.toHaveBeenCalled();
  } finally {
    for (const spy of spies) spy.mockRestore();
    await rm(root, { force: true, recursive: true });
  }
});

test("a stale digest shows additions relative to the closest complete prior grant", () => {
  const stale = { ...grant, digest: "sha256:" + "2".repeat(64) };
  expect(decide([{ ...stale, commands: [] }, stale])).toMatchObject({
    reason: "trust-digest-changed",
    delta: { commands: [], endpoints: [], events: [], secrets: [] },
  });
});

const launcherCases: [string[], boolean][] = await Bun.file(
  join(import.meta.dir, "../../../tests/fixtures/trust/launchers.json"),
).json();

test.each(launcherCases)("recomputes the pin for %j and rejects a forged flag", (argv, pinned) => {
  const commands = [argv];
  const approval = { ...grant, commands };
  const restriction = { trust: { forbidUnpinnedLaunchers: true } };
  const tool = argv[0]!
    .split(/[\\/]/)
    .at(-1)!
    .toLowerCase()
    .replace(/\.(?:exe|cmd|bat)$/, "");
  const index = (pin: boolean) =>
    catalog({
      execSurface: { ...golden.integration, commands, launchers: [{ tool, pinned: pin }] },
    });
  expect(decide([approval], restriction, index(pinned))).toEqual(
    pinned
      ? { id, state: "granted" }
      : { id, state: "policy-blocked", reason: "unpinned-launcher" },
  );
  expect(decide([approval], restriction, index(!pinned))).toEqual({
    id,
    state: "policy-blocked",
    reason: "invalid-surface",
  });
});

test("launcher records must exactly match sorted unique tool and pin pairs", () => {
  const commands = [
    ["npx", "float"],
    ["npx", "other"],
    ["npx", "ok@1.2.3"],
  ];
  const floating = { tool: "npx", pinned: false };
  const fixed = { tool: "npx", pinned: true };
  const evaluate = (launchers: (typeof floating)[]) =>
    decide(
      [{ ...grant, commands }],
      {},
      catalog({ execSurface: { ...golden.integration, commands, launchers } }),
    );
  expect(evaluate([floating, fixed])).toEqual({ id, state: "granted" });
  for (const claims of [
    [],
    [fixed],
    [fixed, floating],
    [floating, fixed, { tool: "other", pinned: true }],
  ]) {
    expect(evaluate(claims)).toEqual({ id, state: "policy-blocked", reason: "invalid-surface" });
  }
});

test("agents with executable frontmatter need a grant and clean agents are not evaluated", () => {
  const agent = "fixture/tools:specialist/reviewer";
  const execSurface = {
    commands: [],
    endpoints: [],
    events: [],
    secrets: [],
    launchers: [],
    frontmatter: ['permissionMode="bypassPermissions"'],
  };
  const gated = catalog({
    id: agent,
    role: "specialist",
    dialect: "claude-code-agent",
    execSurface,
  });
  const approval: Grant = {
    capability: agent,
    origin,
    digest,
    frontmatter: execSurface.frontmatter,
  };
  expect(decide([], {}, gated)).toMatchObject({
    state: "policy-blocked",
    reason: "trust-missing",
    delta: { frontmatter: execSurface.frontmatter },
  });
  expect(decide([approval], {}, gated)).toEqual({ id: agent, state: "granted" });
  expect(decide([{ ...approval, frontmatter: [] }], {}, gated)).toMatchObject({
    reason: "trust-new-surface",
  });
  // The schema refuses frontmatter on hook or server surfaces and an agent surface without it.
  expect(() =>
    decide([], {}, catalog({ execSurface: { ...golden.integration, frontmatter: ["hooks={}"] } })),
  ).toThrow("malformed artifact metadata");
  expect(() =>
    decide([], {}, catalog({ id: agent, role: "specialist", execSurface: golden.integration })),
  ).toThrow("malformed artifact metadata");
  const clean = { ...record, id: agent, role: "specialist", dialect: "claude-code-agent" };
  delete (clean as { origin?: string }).origin;
  const index = { ...base, packages: [{ ...base.packages[0], capabilities: [clean] }] };
  expect(decide([], {}, index)).toBeUndefined();
});

test.each([
  // Python classifies `mcpServers: [existing-server, {local: {command: npx, args: [floating]}}]`.
  ["named server", mcpSequence],
  // Python keeps `{"#1": {command: npx}}` beside a direct `{command: node}` definition.
  ["named server beside a direct one", mcpCollision],
  // Python keeps a `npx floating` command hook beside prompt, agent and http hooks.
  ["command hook beside other hook types", mixedHooks],
])(
  "an agent's inline servers and hooks obey launcher pins despite an exact grant (%s)",
  (_name, execSurface) => {
    const agent = "fixture/tools:specialist/reviewer";
    const index = catalog({
      id: agent,
      role: "specialist",
      dialect: "claude-code-agent",
      execSurface,
    });
    const { launchers: _launchers, ...surface } = execSurface;
    const approval: Grant = { capability: agent, origin, digest, ...surface };
    expect(decide([approval], {}, index)).toEqual({ id: agent, state: "granted" });
    expect(decide([approval], { trust: { forbidUnpinnedLaunchers: true } }, index)).toMatchObject({
      state: "policy-blocked",
      reason: "unpinned-launcher",
    });
  },
);
