import { afterEach, beforeEach, describe, expect, test } from "bun:test";
import { access, mkdir, mkdtemp, readdir, readFile, realpath, rm, symlink } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { envelopeTarget } from "../lib/adapters/envelope.ts";
import { uninstallCliPlugin } from "../lib/adapters/shared/native-cli.ts";
import type { ExecOptions } from "../lib/adapters/shared/native-cli.ts";
import { runDoctor } from "../lib/doctor.ts";
import { removeSkills, updateSkills } from "../lib/gateway-commands.ts";
import { install } from "../lib/install.ts";
import { rollbackGeneration } from "../lib/journal/rollback.ts";
import { arePluginEntriesValid } from "../lib/lockfile.ts";
import { getPackageVersion } from "../lib/package-version.ts";
import bundleCatalog from "../data/bundles.json" with { type: "json" };
import { editState, readState, skillSources, writeLegacyLock } from "./fixtures/state.ts";

/**
 * #584: native adapters honor the requested scope or refuse it before any
 * side effect, keep each scope's marketplace apart, record the registration
 * and reuse it (with its project root) on remove, rollback and recovery.
 */

const claude = {
  agents: ["claude-code"],
  bundle: "review",
  copy: false,
  onConflict: "overwrite",
  projector: "native" as const,
  skills: ["lint", "test"],
  vendor: null,
  yes: true,
};
const PROJECT = { global: false, project: true };
const USER = { global: true, project: false };
const API = "apiVersion: ai-skills.dev/policy/v1\n";

let root: string;
let home: string;
let projectA: string;
let projectB: string;
let realA: string;
let realB: string;
let calls: Array<{ argv: string[]; cwd?: string }>;
let answer: (argv: string[]) => { status: number; stderr: string; stdout: string };

const exec = async (command: string, args: string[], options?: ExecOptions) => {
  const argv = [command, ...args];
  calls.push({ argv, ...(options?.cwd === undefined ? {} : { cwd: options.cwd }) });
  return answer(argv);
};
const forbidSkillsCli = async () => {
  throw new Error("the skills CLI must not run");
};
const ok = () => ({ status: 0, stderr: "", stdout: "ok" });

beforeEach(async () => {
  root = await mkdtemp(join(tmpdir(), "ai-skills-native-scope-"));
  home = join(root, "home");
  projectA = join(root, "a");
  projectB = join(root, "b");
  for (const dir of [home, projectA, projectB]) {
    await mkdir(dir, { recursive: true });
  }
  realA = await realpath(projectA);
  realB = await realpath(projectB);
  calls = [];
  answer = ok;
});

afterEach(async () => rm(root, { force: true, recursive: true }));

function installClaude(
  scope: typeof PROJECT | typeof USER,
  cwd: string,
  skills: string[] = ["lint", "test"],
) {
  return install(
    { ...claude, ...scope, skills },
    forbidSkillsCli,
    () => new Date("2026-12-16T00:00:00.000Z"),
    { cwd, home },
    { exec, warn: () => {} },
  );
}

function remove(
  scope: typeof PROJECT | typeof USER,
  cwd: string,
  warn: (message: string) => void = () => {},
  agents = ["claude-code"],
) {
  return removeSkills(
    { agents, skills: [], yes: true, ...scope },
    { exec, lockEnvironment: { cwd, home }, run: forbidSkillsCli, warn },
  );
}

const argvs = () => calls.map((call) => call.argv);
const uninstalls = () => calls.filter((call) => call.argv.includes("uninstall"));
const exists = (path: string) =>
  access(path).then(
    () => true,
    () => false,
  );

/** Legacy `cli:claude-code` record (no registration fields) for the review plugin. */
const legacyRecord = {
  files: { "lint/SKILL.md": "" },
  projector: "native" as const,
  root: "cli:claude-code",
};

function legacyLock(scope: "global" | "project", agents: Record<string, unknown> = {}) {
  return {
    gatewayVersion: "0.0.0-dev",
    plugins: {
      review: {
        agents: { "claude-code": legacyRecord, ...agents },
        installedAt: "2026-07-10T16:00:00.000Z",
        projector: "native" as const,
        repo: "lgtm-hq/ai-skills",
        sha: "v0.0.0-dev",
        vendor: "lgtm-hq",
        version: "0.0.0-dev",
      },
    },
    scope,
    version: 2,
  };
}

const projectEnvelope = (real: string) => envelopeTarget("claude-code", "project", { home }, real);

describe("Claude Code registrations", () => {
  test("a project install registers its own envelope in the project root", async () => {
    await installClaude(PROJECT, projectA);
    const { marketplace, root: envelope } = projectEnvelope(realA);
    expect(calls).toEqual([
      {
        argv: ["claude", "plugin", "marketplace", "add", envelope, "--scope", "project"],
        cwd: realA,
      },
      {
        argv: ["claude", "plugin", "install", `review@${marketplace}`, "--scope", "project"],
        cwd: realA,
      },
    ]);
    const record = (await readState("project", { cwd: projectA, home })).plugins.review!.agents[
      "claude-code"
    ];
    expect(record).toMatchObject({
      hostScope: "project",
      marketplace,
      root: "cli:claude-code",
      scope: "project",
    });
    expect(record?.digest).toMatch(/^sha256:[0-9a-f]{64}$/);
  });

  test("a user install keeps the user envelope and its name, with no working directory", async () => {
    await installClaude(USER, projectA);
    expect(calls.map((call) => call.cwd)).toEqual([undefined, undefined]);
    expect(argvs()[1]).toEqual([
      "claude",
      "plugin",
      "install",
      "review@ai-skills",
      "--scope",
      "user",
    ]);
    const record = (await readState("global", { cwd: projectA, home })).plugins.review!.agents[
      "claude-code"
    ];
    expect(record).toMatchObject({ hostScope: "user", marketplace: "ai-skills" });
  });

  test("remove runs the project uninstall in the recorded root, not the process directory", async () => {
    await installClaude(USER, projectA);
    await installClaude(PROJECT, projectA);
    calls = [];
    expect(process.cwd()).not.toBe(realA);
    await remove(PROJECT, projectA);
    expect(uninstalls()).toEqual([
      {
        argv: [
          "claude",
          "plugin",
          "uninstall",
          `review@${projectEnvelope(realA).marketplace}`,
          "--scope",
          "project",
        ],
        cwd: realA,
      },
    ]);
  });

  test("a failed project install compensates in the recorded root", async () => {
    await expect(
      install(
        { ...claude, ...PROJECT },
        forbidSkillsCli,
        undefined,
        { cwd: projectA, home },
        { exec, journal: { failBeforeCommit: true }, warn: () => {} },
      ),
    ).rejects.toThrow("rolled back");
    expect(uninstalls()).toEqual([
      {
        argv: [
          "claude",
          "plugin",
          "uninstall",
          `review@${projectEnvelope(realA).marketplace}`,
          "--scope",
          "project",
        ],
        cwd: realA,
      },
    ]);
  });

  test("a legacy record is removed at user scope from the shared marketplace", async () => {
    await writeLegacyLock(legacyLock("project"), { cwd: projectA, home });
    await remove(PROJECT, projectA);
    expect(uninstalls()).toEqual([
      { argv: ["claude", "plugin", "uninstall", "review@ai-skills", "--scope", "user"] },
    ]);
  });

  test("an explicit project reinstall of a legacy user-wide record is refused first", async () => {
    await writeLegacyLock(legacyLock("project"), { cwd: projectA, home });
    const before = await readFile(join(projectA, "ai-skills-lock.json"), "utf8");
    await expect(installClaude(PROJECT, projectA)).rejects.toThrow(
      "Run `sk remove review --project -a claude-code`, then install it again with --project.",
    );
    expect(calls).toEqual([]);
    expect(await readdir(home)).toEqual([]);
    expect(await readFile(join(projectA, "ai-skills-lock.json"), "utf8")).toBe(before);
  });

  test("an uninstall refuses a missing, symlinked or redirected project root", async () => {
    const link = join(root, "link");
    await symlink(projectA, link);
    await mkdir(join(link, "nested"));
    for (const [cwd, why] of [
      [join(root, "gone"), "missing"],
      [link, "not a real directory"],
      [join(link, "nested"), "redirected"],
    ] as const) {
      await expect(
        uninstallCliPlugin({
          agent: "claude-code",
          cwd,
          exec,
          hostScope: "project",
          marketplace: "ai-skills-0123456789ab",
          pluginId: "review",
        }),
      ).rejects.toThrow(why);
    }
    expect(calls).toEqual([]);
  });
});

describe("marketplace isolation", () => {
  const userSkill = (name: string) =>
    join(home, ".ai-skills/native/claude-code/review/skills", name, "SKILL.md");

  test.each([
    ["user first", [USER, PROJECT]],
    ["project first", [PROJECT, USER]],
  ] as const)("%s: a project render never rewrites the user's source", async (_, order) => {
    for (const scope of order) {
      await installClaude(scope, projectA, scope === USER ? ["lint", "test"] : ["lint"]);
    }
    expect(await exists(userSkill("lint"))).toBe(true);
    expect(await exists(userSkill("test"))).toBe(true);
    const project = join(projectEnvelope(realA).root, "review/skills");
    expect((await readdir(project)).sort()).toEqual(["lint"]);
  });

  test("rolling back the user generation keeps the source a project registers", async () => {
    await installClaude(USER, projectA);
    await installClaude(PROJECT, projectA);
    const project = join(projectEnvelope(realA).root, "review/skills/lint/SKILL.md");
    await rollbackGeneration({ env: { cwd: projectA, home }, exec, scope: "global" });
    expect(await exists(userSkill("lint"))).toBe(false);
    expect(await exists(project)).toBe(true);
  });

  test("two projects never share an envelope or a marketplace name", () => {
    expect(projectEnvelope(realA).root).not.toBe(projectEnvelope(realB).root);
    expect(projectEnvelope(realA).marketplace).not.toBe(projectEnvelope(realB).marketplace);
  });
});

describe("Copilot pinning", () => {
  async function installCopilot(sources: Record<string, string>, at = home) {
    return install(
      { ...claude, ...USER, agents: ["copilot"] },
      forbidSkillsCli,
      () => new Date("2026-12-16T00:00:00.000Z"),
      { cwd: projectA, home: at },
      { exec, sourceSkills: sources, warn: () => {} },
    );
  }

  test("installs from its own directory-bound marketplace, never the shared name", async () => {
    // An earlier remote `ai-skills` registration answers "already exists" for that name only.
    answer = (argv) =>
      argv.includes("ai-skills") || argv.some((item) => item.endsWith("@ai-skills"))
        ? { status: 1, stderr: "marketplace ai-skills already exists", stdout: "" }
        : ok();
    await installCopilot(await skillSources(["lint", "test"], join(root, "one/skills")));
    const { marketplace, root: envelope } = envelopeTarget("copilot", "user", { home });
    expect(marketplace).not.toBe("ai-skills");
    expect(argvs()).toEqual([
      ["copilot", "plugin", "marketplace", "add", envelope],
      ["copilot", "plugin", "install", `review@${marketplace}`],
    ]);
    const index = JSON.parse(
      await readFile(join(envelope, ".claude-plugin/marketplace.json"), "utf8"),
    );
    expect(index.name).toBe(marketplace);
  });

  test("different bytes under the same package version record different pins", async () => {
    const other = join(root, "other-home");
    await mkdir(other);
    await installCopilot(await skillSources(["lint", "test"], join(root, "one/skills")));
    const changed = await skillSources(["lint", "test"], join(root, "two/skills"));
    await Bun.write(join(root, "two/skills/lint/SKILL.md"), "# lint, other bytes\n");
    await installCopilot(changed, other);
    const pin = async (at: string) =>
      (await readState("global", { cwd: projectA, home: at })).plugins.review!.agents.copilot!
        .digest!;
    expect(await pin(home)).toMatch(/^sha256:[0-9a-f]{64}$/);
    expect(await pin(other)).not.toBe(await pin(home));
    const plugin = JSON.parse(
      await readFile(
        join(envelopeTarget("copilot", "user", { home }).root, "review/.claude-plugin/plugin.json"),
        "utf8",
      ),
    );
    expect(plugin.version).toBe(`${getPackageVersion()}+sha256.${(await pin(home)).slice(7, 19)}`);
  });

  test("a legacy record from the shared marketplace is refused with migration steps", async () => {
    await writeLegacyLock(
      {
        ...legacyLock("global"),
        plugins: {
          review: {
            ...legacyLock("global").plugins.review,
            agents: { copilot: { ...legacyRecord, root: "cli:copilot" } },
          },
        },
      },
      { cwd: projectA, home },
    );
    await expect(
      installCopilot(await skillSources(["lint", "test"], join(root, "one/skills"))),
    ).rejects.toThrow("Run `sk remove review --global -a copilot`");
    expect(calls).toEqual([]);
  });
});

describe("read-only scope validation", () => {
  test("a refused host stops a multi-host request before any probe or state", async () => {
    const systemPath = join(root, "policy.yaml");
    await Bun.write(systemPath, API + "hosts: {claude-code: {modes: [native-plugin]}}");
    await expect(
      install(
        { ...claude, ...PROJECT, agents: ["claude-code", "cursor"] },
        forbidSkillsCli,
        undefined,
        { cwd: projectA, home },
        { exec, policyInputs: { env: {}, systemPath } },
      ),
    ).rejects.toThrow("cursor native-plugin cannot deliver to project scope");
    expect(calls).toEqual([]);
    expect(await readdir(home)).toEqual([]);
  });

  test.each([
    ["stale", "0.0.0-old"],
    ["current", getPackageVersion()],
  ])("updating a %s legacy project-native Cursor record is refused cleanly", async (_, version) => {
    const lock = legacyLock("project", {
      cursor: {
        files: { ".claude-plugin/plugin.json": "abc" },
        projector: "native" as const,
        root: join(projectA, ".cursor/plugins/local/review"),
      },
    });
    delete (lock.plugins.review.agents as Record<string, unknown>)["claude-code"];
    lock.plugins.review.version = version;
    await writeLegacyLock(lock, { cwd: projectA, home });
    await expect(
      updateSkills(
        { agents: ["cursor"], global: false, project: true, skills: [], yes: true },
        { exec, isInstalled: async () => true, lockEnvironment: { cwd: projectA, home } },
      ),
    ).rejects.toThrow("use --mode repo-materialize at project scope");
    expect(calls).toEqual([]);
    expect(await readdir(home)).toEqual([]);
  });

  test("Copilot is never probed at project scope: repo-materialize is the only mode", async () => {
    answer = () => ({ status: 1, stderr: "Error: login required", stdout: "" });
    await install(
      { ...claude, ...PROJECT, agents: ["copilot"], projector: null },
      forbidSkillsCli,
      undefined,
      { cwd: projectA, home },
      { exec, sourceSkills: await skillSources(["lint", "test"], join(root, "one/skills")) },
    );
    expect(calls).toEqual([]);
    const record = (await readState("project", { cwd: projectA, home })).plugins.review!.agents
      .copilot;
    expect(record?.mode).toBe("repo-materialize");
  });
});

describe("cross-scope ownership", () => {
  /** Project B holds the user registration through a legacy record in its receipt. */
  async function legacyHolderInB(): Promise<void> {
    await installClaude(PROJECT, projectB);
    await editState("project", { cwd: projectB, home }, (plugins) => {
      const record = plugins.review!.agents["claude-code"]!;
      delete record.hostScope;
      delete record.marketplace;
      delete record.digest;
    });
  }

  test("keeps a user registration another project's receipt still records", async () => {
    await legacyHolderInB();
    await installClaude(USER, projectA);
    calls = [];
    await remove(USER, projectA);
    expect(uninstalls()).toEqual([]);
    expect((await readState("global", { cwd: projectA, home })).plugins.review).toBeUndefined();
  });

  test("uninstalls when every other project has its own project registration", async () => {
    await installClaude(PROJECT, projectB);
    await installClaude(USER, projectA);
    calls = [];
    await remove(USER, projectA);
    expect(uninstalls()).toEqual([
      { argv: ["claude", "plugin", "uninstall", "review@ai-skills", "--scope", "user"] },
    ]);
  });

  test.each([
    ["a malformed receipt", "file"],
    ["a dangling receipt link", "receipt-link"],
    ["a dangling project link", "project-link"],
  ] as const)("%s keeps the user registration with a warning", async (_, kind) => {
    await installClaude(USER, projectA);
    const projects = join(home, ".ai-skills/state/projects");
    if (kind === "file") {
      await mkdir(join(projects, "broken"), { recursive: true });
      await Bun.write(join(projects, "broken/receipt.json"), "{not json");
    } else if (kind === "receipt-link") {
      await mkdir(join(projects, "broken"), { recursive: true });
      await symlink(join(root, "missing.json"), join(projects, "broken/receipt.json"));
    } else {
      await mkdir(projects, { recursive: true });
      await symlink(join(root, "missing-dir"), join(projects, "broken"));
    }
    calls = [];
    const warnings: string[] = [];
    await remove(USER, projectA, (message) => warnings.push(message));
    expect(uninstalls()).toEqual([]);
    expect(warnings.some((message) => message.includes("cannot read"))).toBe(true);
  });

  test("a malformed sibling lock keeps the user registration with a warning", async () => {
    await writeLegacyLock(legacyLock("project"), { cwd: projectA, home });
    await mkdir(join(home, ".ai-skills"), { recursive: true });
    await Bun.write(join(home, ".ai-skills/lock.json"), "{not json");
    const warnings: string[] = [];
    await remove(PROJECT, projectA, (message) => warnings.push(message));
    expect(uninstalls()).toEqual([]);
    expect(warnings.some((message) => message.includes("cannot read the global state"))).toBe(true);
  });

  test("an impossible host scope is rejected, never trusted to skip the guard", async () => {
    await installClaude(USER, projectA);
    const impossible = legacyLock("project", {
      copilot: { ...legacyRecord, hostScope: "project", root: "cli:copilot" },
    });
    expect(arePluginEntriesValid(impossible.plugins)).toBe(false);
    expect(
      arePluginEntriesValid(
        legacyLock("project", { cursor: { ...legacyRecord, hostScope: "user", root: "/x" } })
          .plugins,
      ),
    ).toBe(false);
    await writeLegacyLock(impossible, { cwd: projectA, home });
    calls = [];
    await expect(remove(PROJECT, projectA, () => {}, ["copilot"])).rejects.toThrow();
    expect(uninstalls()).toEqual([]);
  });

  test("rollback keeps an inverse uninstall another scope still records", async () => {
    await installClaude(USER, projectA);
    await legacyHolderInB();
    const env = { cwd: projectA, home };
    const planned = await rollbackGeneration({ dryRun: true, env, scope: "global" });
    expect(planned.ops.some((item) => item.op.kind === "host-exec")).toBe(false);
    expect(planned.remaining).toContainEqual(
      expect.stringContaining("kept: another scope still records this registration"),
    );
    expect(planned.text).toContain("kept: another scope still records this registration");
    calls = [];
    const applied = await rollbackGeneration({ env, exec, scope: "global" });
    expect(uninstalls()).toEqual([]);
    expect(applied.remaining).toContainEqual(
      expect.stringContaining("kept: another scope still records this registration"),
    );
  });

  test("doctor cutover uninstalls exactly once, inside the install's state lock", async () => {
    await installClaude(USER, projectA);
    calls = [];
    answer = (argv) =>
      argv.length === 2 && argv[1] === "plugin"
        ? { status: 1, stderr: "error: unknown command 'plugin'", stdout: "" }
        : ok();
    await runDoctor(
      {
        agents: ["claude-code"],
        global: true,
        migrate: "claude-code",
        project: false,
        repair: false,
        yes: true,
      },
      {
        exec,
        home,
        installExtras: {
          exec,
          // The migrate reinstalls the whole recorded bundle.
          sourceSkills: await skillSources(bundleCatalog.groups.review.skills, join(root, "all")),
          warn: () => {},
        },
        lockEnvironment: { cwd: projectA, home },
        log: () => {},
        warn: () => {},
      },
    );
    expect(uninstalls()).toEqual([
      { argv: ["claude", "plugin", "uninstall", "review@ai-skills", "--scope", "user"] },
    ]);
    expect(
      (await readState("global", { cwd: projectA, home })).plugins.review!.agents["claude-code"]
        ?.projector,
    ).toBe("explode");
  });
});
