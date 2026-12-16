import { afterEach, beforeEach, describe, expect, spyOn, test } from "bun:test";
import * as childProcess from "node:child_process";
import * as fsPromises from "node:fs/promises";

import { claudeCliAdapter } from "../lib/adapters/claude-code/cli.ts";
import { envelopeTarget } from "../lib/adapters/envelope.ts";
import { copilotCliAdapter } from "../lib/adapters/copilot/cli.ts";
import { cursorDropAdapter } from "../lib/adapters/cursor/drop-adapter.ts";
import { assertBuiltinPlan } from "../lib/adapters/index.ts";
import { skillExplodeAdapter } from "../lib/adapters/shared/skill-explode-adapter.ts";
import type { AdapterPlan, PlanInput, SupportRequest } from "../lib/adapters/types.ts";
import { memoryFs } from "./fixtures/memory-fs.ts";
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { CHECKOUT_ROOT } from "../lib/paths.ts";
import type { MemoryNode } from "./fixtures/memory-fs.ts";

const HOME = "/virtual/home";
const CWD = "/virtual/repo";
const CATALOG = "/virtual/catalog/skills";

const catalog: Record<string, MemoryNode> = {
  [`${CATALOG}/lint/SKILL.md`]: "# lint\n",
  [`${CATALOG}/lint/docs/guide.md`]: "guide\n",
  [`${CATALOG}/lint/GUIDE.md`]: { link: "docs/guide.md" },
  [`${CATALOG}/test/SKILL.md`]: "# test\n",
};

function input(host: string, overrides: Partial<PlanInput> = {}, extra = {}): PlanInput {
  return {
    env: { cwd: CWD, home: HOME },
    fs: memoryFs({ ...catalog, ...extra }),
    host,
    kept: {
      description: "Review",
      pluginId: "review",
      skills: ["lint", "test"].map((name) => ({ name, source: `${CATALOG}/${name}` })),
      version: "1.2.3",
    },
    mode: "user-explode",
    owned: [],
    role: "skill",
    scope: "user",
    ...overrides,
  };
}

const summarize = (plan: AdapterPlan) =>
  plan.ops.map((op) =>
    op.kind === "host-exec"
      ? `${op.kind} ${op.argv.join(" ")}`
      : `${op.kind} ${op.path}${op.kind === "symlink" ? ` -> ${op.target}` : ""}`,
  );

describe("plan() purity", () => {
  const spies: Array<{ mockRestore(): void }> = [];
  beforeEach(() => {
    // Every real fs and process entry point throws: plans read only through input.fs.
    for (const name of Object.keys(fsPromises) as Array<keyof typeof fsPromises>) {
      if (typeof fsPromises[name] === "function") {
        spies.push(
          spyOn(fsPromises, name).mockImplementation((() => {
            throw new Error(`plan() called fs.${String(name)}`);
          }) as never),
        );
      }
    }
    for (const name of ["spawn", "spawnSync", "exec", "execFile", "execSync"] as const) {
      spies.push(
        spyOn(childProcess, name).mockImplementation((() => {
          throw new Error(`plan() executed ${name}`);
        }) as never),
      );
    }
    spies.push(
      spyOn(Bun, "spawn").mockImplementation((() => {
        throw new Error("plan() executed Bun.spawn");
      }) as never),
    );
  });
  afterEach(() => {
    for (const spy of spies.splice(0)) {
      spy.mockRestore();
    }
  });

  test("the harness blocks real filesystem and process access", async () => {
    expect(() => fsPromises.writeFile("/tmp/never", "x")).toThrow("plan() called fs.writeFile");
    expect(() => fsPromises.lstat("/tmp")).toThrow("plan() called fs.lstat");
    expect(() => childProcess.spawn("true")).toThrow("plan() executed spawn");
    const view = memoryFs({});
    expect(() => (view as unknown as { writeFile: unknown }).writeFile).toThrow(
      "non-read filesystem method writeFile",
    );
  });

  test("skill-explode plans store writes and dest symlinks from the read-only view", async () => {
    const plan = await skillExplodeAdapter.plan(input("codex"));
    assertBuiltinPlan(plan);
    expect(plan.roots).toEqual([`${HOME}/.codex/skills`, `${HOME}/.agents/skills`]);
    expect(summarize(plan)).toEqual([
      `mkdir ${HOME}/.agents/skills/lint`,
      `symlink ${HOME}/.agents/skills/lint/GUIDE.md -> docs/guide.md`,
      `write-file ${HOME}/.agents/skills/lint/SKILL.md`,
      `mkdir ${HOME}/.agents/skills/lint/docs`,
      `write-file ${HOME}/.agents/skills/lint/docs/guide.md`,
      `mkdir ${HOME}/.codex/skills`,
      `symlink ${HOME}/.codex/skills/lint -> ${HOME}/.agents/skills/lint`,
      `mkdir ${HOME}/.agents/skills/test`,
      `write-file ${HOME}/.agents/skills/test/SKILL.md`,
      `mkdir ${HOME}/.codex/skills`,
      `symlink ${HOME}/.codex/skills/test -> ${HOME}/.agents/skills/test`,
    ]);
  });

  test("skill-explode replaces an owned copy-mode dest with a hash-checked remove", async () => {
    const plan = await skillExplodeAdapter.plan(
      input(
        "cursor",
        { mode: "repo-materialize", options: { copy: true }, owned: ["lint"], scope: "project" },
        {
          [`${CWD}/.cursor/skills/lint/SKILL.md`]: "# old lint\n",
        },
      ),
    );
    expect(plan.roots).toEqual([`${CWD}/.cursor/skills`]);
    expect(summarize(plan).slice(0, 2)).toEqual([
      `remove-owned ${CWD}/.cursor/skills/lint`,
      `mkdir ${CWD}/.cursor/skills/lint`,
    ]);
    const removal = plan.ops[0]!;
    expect(removal.kind === "remove-owned" && removal.expectHash.startsWith("tree:")).toBe(true);
  });

  test("skill-explode skips a byte-identical unowned dest and notes it", async () => {
    const plan = await skillExplodeAdapter.plan(
      input("codex", {}, { [`${HOME}/.codex/skills/test/SKILL.md`]: "# test\n" }),
    );
    expect(summarize(plan).some((line) => line.includes("/test"))).toBe(false);
    expect(plan.notes).toEqual([
      `skipped identical ${HOME}/.codex/skills/test (not claiming test on codex)`,
    ]);
  });

  test("skill-explode refuses a colliding dest before anything is written", async () => {
    await expect(
      skillExplodeAdapter.plan(
        input("codex", {}, { [`${HOME}/.codex/skills/lint/SKILL.md`]: "# someone else\n" }),
      ),
    ).rejects.toThrow("Destination collision with local or unowned content");
  });

  test("cursor-drop replaces owned skills and leaves untracked files alone", async () => {
    const root = `${HOME}/.cursor/plugins/local/review`;
    const plan = await cursorDropAdapter.plan(
      input(
        "cursor",
        { mode: "native-plugin", owned: ["lint", "retired"] },
        {
          [`${root}/skills/retired/SKILL.md`]: "# retired\n",
          [`${root}/skills/lint/SKILL.md`]: "# old lint\n",
          [`${root}/NOTES.md`]: "mine\n",
        },
      ),
    );
    assertBuiltinPlan(plan);
    expect(plan.roots).toEqual([root]);
    const lines = summarize(plan);
    expect(lines[0]).toBe(`remove-owned ${root}/skills/retired/SKILL.md`);
    expect(lines).toContain(`write-file ${root}/skills/lint/SKILL.md`);
    expect(lines).toContain(`write-file ${root}/.claude-plugin/plugin.json`);
    expect(lines.some((line) => line.includes("NOTES.md"))).toBe(false);
  });

  test("cursor-drop refuses an unowned, non-empty plugin directory", async () => {
    await expect(
      cursorDropAdapter.plan(
        input(
          "cursor",
          { mode: "native-plugin" },
          {
            [`${HOME}/.cursor/plugins/local/review/README.md`]: "someone else\n",
          },
        ),
      ),
    ).rejects.toThrow("Refusing to overwrite unowned Cursor plugin");
  });

  test.each([
    [claudeCliAdapter, "claude-code", "claude", ["--scope", "user"]],
    [copilotCliAdapter, "copilot", "copilot", []],
  ] as const)(
    "%#: CLI adapters render a local envelope and register only that directory",
    async (adapter, host, binary, scope) => {
      const plan = await adapter.plan(input(host, { mode: "native-plugin" }));
      assertBuiltinPlan(plan);
      const envelope = `${HOME}/.ai-skills/native/${host}`;
      // Claude keeps the name earlier installs registered; Copilot's is
      // derived from its directory, so "already exists" can only be it.
      const name = envelopeTarget(host, "user", { home: HOME }).marketplace;
      expect(name).toBe(host === "claude-code" ? "ai-skills" : name);
      expect(name === "ai-skills").toBe(host === "claude-code");
      expect(plan.roots).toEqual([envelope]);
      expect(plan.registration).toMatchObject({ hostScope: "user", marketplace: name });
      expect(plan.registration?.digest).toMatch(/^sha256:[0-9a-f]{64}$/);
      const execs = plan.ops.filter((op) => op.kind === "host-exec");
      expect(execs.map((op) => op.argv)).toEqual([
        [binary, "plugin", "marketplace", "add", envelope, ...scope],
        [binary, "plugin", "install", `review@${name}`, ...scope],
      ]);
      // A user registration does not depend on the working directory.
      expect(execs.map((op) => op.cwd)).toEqual([undefined, undefined]);
      // No marketplace argument names a remote owner/repo source.
      for (const op of execs) {
        for (const argument of op.argv.slice(3)) {
          expect(argument).not.toMatch(/^[\w.-]+\/[\w.-]+(@.*)?$/);
          expect(argument).not.toMatch(/^(https?|git|ssh):/);
        }
      }
      const written = summarize(plan).filter((line) => line.startsWith("write-file"));
      expect(written).toEqual([
        `write-file ${envelope}/.claude-plugin/marketplace.json`,
        `write-file ${envelope}/review/.claude-plugin/plugin.json`,
        `write-file ${envelope}/review/skills/lint/SKILL.md`,
        `write-file ${envelope}/review/skills/lint/docs/guide.md`,
        `write-file ${envelope}/review/skills/test/SKILL.md`,
      ]);
      const marketplace = plan.ops.find(
        (op) => op.kind === "write-file" && op.path.endsWith("marketplace.json"),
      );
      expect(
        JSON.parse(
          new TextDecoder().decode(
            marketplace?.kind === "write-file" ? marketplace.content : undefined,
          ),
        ),
      ).toEqual({
        name,
        owner: { name: "lgtm-hq" },
        plugins: [
          {
            description: "Review",
            name: "review",
            source: "./review",
            version: `1.2.3+sha256.${plan.registration!.digest.slice(7, 19)}`,
          },
        ],
      });
    },
  );

  test("the published version binds the plugin to its content digest", async () => {
    const one = await claudeCliAdapter.plan(input("claude-code", { mode: "native-plugin" }));
    const other = await claudeCliAdapter.plan(
      input(
        "claude-code",
        { mode: "native-plugin" },
        { [`${CATALOG}/lint/SKILL.md`]: "# changed\n" },
      ),
    );
    // Same package version, different bytes: different pins.
    expect(one.registration!.digest).not.toBe(other.registration!.digest);
    const again = await claudeCliAdapter.plan(input("claude-code", { mode: "native-plugin" }));
    expect(again.registration!.digest).toBe(one.registration!.digest);
  });

  test("Claude Code project plans use the project's own envelope, scope and root", async () => {
    const project = { [`${CWD}/.keep`]: "" };
    const plan = await claudeCliAdapter.plan(
      input(
        "claude-code",
        {
          mode: "native-plugin",
          options: { projectRoot: { cwd: CWD, identity: "7:7" } },
          scope: "project",
        },
        project,
      ),
    );
    const { marketplace, root } = envelopeTarget("claude-code", "project", { home: HOME }, CWD);
    // Never the user's envelope or its shared name.
    expect(root.startsWith(`${HOME}/.ai-skills/native/projects/`)).toBe(true);
    expect(marketplace).not.toBe("ai-skills");
    expect(plan.roots).toEqual([root]);
    expect(plan.registration).toMatchObject({
      hostScope: "project",
      marketplace,
      projectRoot: CWD,
    });
    const execs = plan.ops.filter((op) => op.kind === "host-exec");
    expect(execs.map((op) => [op.argv, op.compensate, op.cwd])).toEqual([
      [["claude", "plugin", "marketplace", "add", root, "--scope", "project"], null, CWD],
      [
        ["claude", "plugin", "install", `review@${marketplace}`, "--scope", "project"],
        ["claude", "plugin", "uninstall", `review@${marketplace}`, "--scope", "project"],
        CWD,
      ],
    ]);
    // Another project gets another envelope and name.
    const other = envelopeTarget("claude-code", "project", { home: HOME }, "/virtual/other");
    expect(other.root).not.toBe(root);
    expect(other.marketplace).not.toBe(marketplace);
  });

  test.each([
    [copilotCliAdapter, "copilot"],
    [cursorDropAdapter, "cursor"],
  ] as const)(
    "%#: a native project plan is rejected before any fs read, exec or write",
    async (adapter, host) => {
      const reads: string[] = [];
      const fs = new Proxy({} as PlanInput["fs"], {
        get: (_target, name) => () => {
          reads.push(String(name));
          throw new Error(`plan read fs.${String(name)}`);
        },
      });
      await expect(
        adapter.plan({ ...input(host, { mode: "native-plugin", scope: "project" }), fs }),
      ).rejects.toThrow(`${host} native-plugin cannot deliver to project scope`);
      await expect(
        adapter.plan({ ...input(host, { mode: "native-plugin", scope: "project" }), fs }),
      ).rejects.toThrow("use --mode repo-materialize at project scope");
      expect(reads).toEqual([]);
    },
  );

  test("Copilot refuses an unpinned artifact", async () => {
    const unpinned = input("copilot", { mode: "native-plugin" });
    await expect(
      copilotCliAdapter.plan({ ...unpinned, kept: { ...unpinned.kept, version: "" } }),
    ).rejects.toThrow("no pinned version");
  });

  test("CLI envelopes keep other plugins listed and drop this plugin's stale files", async () => {
    const envelope = `${HOME}/.ai-skills/native/claude-code`;
    const plan = await claudeCliAdapter.plan(
      input(
        "claude-code",
        { mode: "native-plugin" },
        {
          [`${envelope}/.claude-plugin/marketplace.json`]: JSON.stringify({
            plugins: [{ name: "git-pr", source: "./git-pr" }, { name: "review" }],
          }),
          [`${envelope}/review/skills/retired/SKILL.md`]: "# retired\n",
        },
      ),
    );
    expect(summarize(plan)[0]).toBe(`remove-owned ${envelope}/review/skills/retired/SKILL.md`);
    const index = plan.ops.find(
      (op) => op.kind === "write-file" && op.path.endsWith("marketplace.json"),
    );
    const parsed = JSON.parse(
      new TextDecoder().decode(index?.kind === "write-file" ? index.content : undefined),
    );
    expect(parsed.plugins.map((plugin: { name: string }) => plugin.name)).toEqual([
      "git-pr",
      "review",
    ]);
  });
});

describe("skill names at plan time", () => {
  const traversal = (host: string) =>
    input(host, {
      kept: {
        description: "Review",
        pluginId: "review",
        skills: [{ name: "../escape", source: `${CATALOG}/lint` }],
        version: "1.2.3",
      },
      mode: host === "codex" ? "user-explode" : "native-plugin",
    });

  test.each([
    [cursorDropAdapter, "cursor"],
    [claudeCliAdapter, "claude-code"],
    [copilotCliAdapter, "copilot"],
    [skillExplodeAdapter, "codex"],
  ] as const)(
    "%#: rejects a traversal-style skill name before composing paths",
    async (adapter, host) => {
      await expect(adapter.plan(traversal(host))).rejects.toThrow(
        'Refusing skill name "../escape": must be kebab-case',
      );
    },
  );
});

describe("envelope marketplace index", () => {
  const envelope = `${HOME}/.ai-skills/native/claude-code`;
  const index = `${envelope}/.claude-plugin/marketplace.json`;

  test("fails the plan closed on a malformed index instead of dropping other plugins", async () => {
    await expect(
      claudeCliAdapter.plan(
        input("claude-code", { mode: "native-plugin" }, { [index]: "{not json" }),
      ),
    ).rejects.toThrow(`Refusing to rewrite malformed marketplace index ${index}`);
  });

  test("surfaces an unreadable index (EACCES) as a plan failure", async () => {
    const view = memoryFs({ ...catalog, [index]: "{}" });
    const denied = Object.assign(new Error(`EACCES: permission denied, open '${index}'`), {
      code: "EACCES",
    });
    const unreadable = new Proxy(view, {
      get(target, property) {
        const value = Reflect.get(target, property);
        if (property !== "readFile") {
          return value;
        }
        return async (path: string) => {
          if (path === index) {
            throw denied;
          }
          return (value as typeof view.readFile)(path);
        };
      },
    });
    await expect(
      claudeCliAdapter.plan({ ...input("claude-code", { mode: "native-plugin" }), fs: unreadable }),
    ).rejects.toThrow("EACCES");
  });
});

describe("support reports", () => {
  const request = (host: string, overrides: Partial<SupportRequest> = {}): SupportRequest => ({
    host,
    localSource: true,
    mode: "native-plugin",
    role: "skill",
    scope: "user",
    ...overrides,
  });
  const ids = (adapter: typeof claudeCliAdapter, req: SupportRequest) =>
    adapter.support(req).deviations.map((deviation) => deviation.id);

  test("record the shared-name deviation only where the fixed user name is kept (#584)", () => {
    expect(ids(claudeCliAdapter, request("claude-code"))).toEqual(["existing-marketplace-kept"]);
    // Project and Copilot envelopes have names derived from their directory.
    expect(ids(claudeCliAdapter, request("claude-code", { scope: "project" }))).toEqual([]);
    expect(ids(copilotCliAdapter, request("copilot"))).toEqual([]);
  });

  test.each([
    [claudeCliAdapter, "claude-code", { project: true, user: true }],
    [copilotCliAdapter, "copilot", { project: false, user: true }],
    [cursorDropAdapter, "cursor", { project: false, user: true }],
  ] as const)(
    "%#: list every scope with its support and evidence records",
    (adapter, host, supported) => {
      for (const scope of ["user", "project"] as const) {
        const report = adapter.support(request(host, { scope }));
        expect(report.scopes?.map((entry) => [entry.scope, entry.supported])).toEqual([
          ["user", supported.user],
          ["project", supported.project],
        ]);
        for (const entry of report.scopes ?? []) {
          expect(entry.evidence.length).toBeGreaterThan(0);
        }
      }
    },
  );

  test("cite evidence records that exist in the repository", async () => {
    for (const [adapter, host] of [
      [claudeCliAdapter, "claude-code"],
      [copilotCliAdapter, "copilot"],
      [cursorDropAdapter, "cursor"],
    ] as const) {
      for (const entry of adapter.support(request(host)).scopes ?? []) {
        for (const reference of entry.evidence) {
          if (reference.startsWith("https://")) {
            continue;
          }
          const path = join(CHECKOUT_ROOT, reference.split("#")[0]!);
          expect(existsSync(path)).toBe(true);
        }
      }
    }
  });

  test("Cursor project scope cites the six adapter-missing IDE records", () => {
    const user = cursorDropAdapter.support(request("cursor"));
    expect(user).toMatchObject({ deviations: [], route: "available", state: "unverified" });
    const project = cursorDropAdapter.support(request("cursor", { scope: "project" }));
    expect(project).toMatchObject({
      deviations: [],
      route: "unavailable",
      state: "adapter-missing",
    });
    const cells = project.scopes?.find((entry) => entry.scope === "project")?.evidence ?? [];
    expect(cells).toEqual(
      ["skill", "instruction", "specialist", "workflow", "lifecycle", "integration"].map(
        (role) => `docs/parity/evidence/cursor/ide/none/${role}-project-native-plugin.yaml`,
      ),
    );
    for (const cell of cells) {
      const text = readFileSync(join(CHECKOUT_ROOT, cell), "utf8");
      expect(text).toContain("state: adapter-missing");
      expect(text).toContain("observed: absent");
    }
    expect(project.reason).toContain("cursor native-plugin cannot deliver to project scope");
    expect(project.reason).toContain("--mode repo-materialize");
  });

  test.each([
    [copilotCliAdapter, "copilot", "copilot-cli has no project-scoped plugins"],
    [cursorDropAdapter, "cursor", "<repo>/.cursor/plugins/local"],
  ] as const)("%#: refuse native project scope for every role", (adapter, host, why) => {
    for (const role of ["skill", "instruction", "specialist", "workflow"] as const) {
      const report = adapter.support(request(host, { role, scope: "project" }));
      expect(report.route).toBe("unavailable");
      expect(report.reason).toContain(`${host} native-plugin cannot deliver to project scope`);
      expect(report.reason).toContain(why);
      expect(report.reason).toContain("use --mode repo-materialize at project scope");
    }
  });

  test("make native unavailable without a local artifact instead of using a remote source", () => {
    for (const [adapter, host] of [
      [claudeCliAdapter, "claude-code"],
      [copilotCliAdapter, "copilot"],
      [cursorDropAdapter, "cursor"],
    ] as const) {
      const report = adapter.support(request(host, { localSource: false }));
      expect(report.route).toBe("unavailable");
      expect(report.reason).toContain("never fetch a remote source");
    }
  });

  test("refuse other modes, roles and hosts", () => {
    expect(skillExplodeAdapter.support(request("codex")).reason).toContain("not native-plugin");
    expect(
      skillExplodeAdapter.support(request("codex", { mode: "user-explode", scope: "project" }))
        .reason,
    ).toContain("project scope uses repo-materialize");
    const workflow = skillExplodeAdapter.support(
      request("codex", { mode: "user-explode", role: "workflow" }),
    );
    expect(workflow.route).toBe("unavailable");
    expect(workflow.state).toBe("unverified");
    expect(workflow.reason).toContain("not tested");
    expect(
      skillExplodeAdapter.support(request("codex", { mode: "user-explode", role: "lifecycle" }))
        .reason,
    ).toContain("has no projection");
    expect(claudeCliAdapter.support(request("cursor")).route).toBe("unavailable");
    expect(skillExplodeAdapter.support(request("codex", { mode: "user-explode" })).route).toBe(
      "available",
    );
  });
});
