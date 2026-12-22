import { afterEach, beforeEach, describe, expect, test } from "bun:test";
import {
  access,
  chmod,
  lstat,
  mkdir,
  mkdtemp,
  readdir,
  readFile,
  realpath,
  rename,
  rm,
  symlink,
} from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, relative } from "node:path";

import { claudeCliAdapter } from "../lib/adapters/claude-code/cli.ts";
import { copilotCliAdapter } from "../lib/adapters/copilot/cli.ts";
import { canonicalPath, envelopeTarget } from "../lib/adapters/envelope.ts";
import { applyPlan } from "../lib/adapters/execute.ts";
import { nodeReadOnlyFs } from "../lib/adapters/fs.ts";
import { nativeRecordRefusal } from "../lib/adapters/shared/cli-registrations.ts";
import {
  cliUninstallOp,
  directoryIdentity,
  pinnedExecRoot,
  runHostCommand,
  spawnExec,
  uninstallCliPlugin,
} from "../lib/adapters/shared/native-cli.ts";
import type { ExecOptions, PinnedRoot } from "../lib/adapters/shared/native-cli.ts";
import type { AdapterPlan, Op, ReadOnlyFs } from "../lib/adapters/types.ts";
import { removeLockedAgentProjection, runDoctor } from "../lib/doctor.ts";
import { removeSkills, updateSkills } from "../lib/gateway-commands.ts";
import { batchesFromCliOptions, install } from "../lib/install.ts";
import { readReceipt, writeReceipt } from "../lib/journal/receipts.ts";
import { recoverState } from "../lib/journal/recover.ts";
import { rollbackGeneration } from "../lib/journal/rollback.ts";
import { arePluginEntriesValid, hashFile } from "../lib/lockfile.ts";
import { parseArguments } from "../lib/options.ts";
import { getPackageVersion } from "../lib/package-version.ts";
import { PACKAGE_ROOT } from "../lib/paths.ts";
import bundleCatalog from "../data/bundles.json" with { type: "json" };
import { editState, readState, skillSources, writeLegacyLock } from "./fixtures/state.ts";

/**
 * #584: native adapters honor the requested scope or refuse it before any
 * side effect, keep each scope's marketplace apart, record the registration
 * and reuse it (with its project root) on remove, rollback and recovery.
 */

test("project uninstall planning rejects a missing project root", () => {
  expect(() => cliUninstallOp("claude-code", "review", { hostScope: "project" })).toThrow(
    "a project-scoped registration needs its project root",
  );
});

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
let realHome: string;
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
  realHome = await realpath(home);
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

const projectEnvelope = (real: string) =>
  envelopeTarget("claude-code", "project", { home, realHome }, real);

/** A path under the home, through its real path (what a derived marketplace registers). */
const canonical = (path: string) => join(realHome, relative(home, path));

describe("Claude Code registrations", () => {
  test("a project install registers its own envelope in the project root", async () => {
    await installClaude(PROJECT, projectA);
    const { marketplace, root: envelope } = projectEnvelope(realA);
    expect(calls).toEqual([
      {
        argv: ["claude", "plugin", "marketplace", "add", canonical(envelope), "--scope", "project"],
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
      "Run `sk remove --bundle review --scope project -a claude-code -y`, then restore it " +
        "with `sk install --bundle review --scope project -a claude-code -y`.",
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
          // Some identity: the missing, linked or redirected root is refused first.
          cwdIdentity: "1:1",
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
    const { marketplace, root: envelope } = envelopeTarget("copilot", "user", {
      home,
      realHome,
    });
    expect(marketplace).not.toBe("ai-skills");
    expect(argvs()).toEqual([
      ["copilot", "plugin", "marketplace", "add", canonical(envelope)],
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
        join(
          envelopeTarget("copilot", "user", { home, realHome }).root,
          "review/.claude-plugin/plugin.json",
        ),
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
    ).rejects.toThrow("Run `sk remove --bundle review --scope user -a copilot -y`");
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

/** Project `cwd` holds the user registration through a legacy record in its receipt. */
async function legacyHolder(cwd: string): Promise<void> {
  await installClaude(PROJECT, cwd);
  await editState("project", { cwd, home }, (plugins) => {
    const record = plugins.review!.agents["claude-code"]!;
    delete record.hostScope;
    delete record.marketplace;
    delete record.digest;
  });
}

describe("pinned project roots", () => {
  test("a root swapped for a link mid-removal is refused, never followed", async () => {
    await installClaude(PROJECT, projectA);
    await install(
      {
        ...claude,
        ...PROJECT,
        bundle: "git-pr",
        skills: bundleCatalog.groups["git-pr"].skills,
      },
      forbidSkillsCli,
      undefined,
      { cwd: projectA, home },
      { exec, warn: () => {} },
    );
    calls = [];
    const moved = join(root, "a-moved");
    await expect(
      removeSkills(
        { agents: ["claude-code"], skills: [], yes: true, ...PROJECT },
        {
          exec,
          journal: {
            afterOp: async (index) => {
              if (index === 0) {
                // Swap the project for a link to another project mid-removal.
                await rename(projectA, moved);
                await symlink(projectB, projectA);
              }
            },
          },
          lockEnvironment: { cwd: projectA, home },
          run: forbidSkillsCli,
          warn: () => {},
        },
      ),
    ).rejects.toThrow("not a real directory");
    expect(calls.length).toBeGreaterThan(0);
    expect(calls.every((call) => call.cwd === realA)).toBe(true);
    expect(calls.some((call) => call.cwd === realB)).toBe(false);
  });

  test("a root replaced by another directory is refused by its pinned identity", async () => {
    const identity = await directoryIdentity(realA);
    await rename(projectA, join(root, "a-moved"));
    await mkdir(projectA);
    await expect(
      uninstallCliPlugin({
        agent: "claude-code",
        cwd: realA,
        cwdIdentity: identity!,
        exec,
        hostScope: "project",
        marketplace: "ai-skills-0123456789ab",
        pluginId: "review",
      }),
    ).rejects.toThrow("replaced since it was validated");
    expect(calls).toEqual([]);
  });

  test("an older project op without a recorded root uses the transaction's root or is refused", async () => {
    const op: Op = {
      argv: ["claude", "plugin", "install", "review@ai-skills-0123456789ab", "--scope", "project"],
      compensate: [
        "claude",
        "plugin",
        "uninstall",
        "review@ai-skills-0123456789ab",
        "--scope",
        "project",
      ],
      kind: "host-exec",
      step: "plugin-install",
    };
    const plan = (scope: "user" | "project"): AdapterPlan => ({
      adapter: "claude-cli",
      host: "claude-code",
      mode: "native-plugin",
      notes: [],
      ops: [op],
      pluginId: "review",
      recovery: "compensating",
      role: "skill",
      roots: [realA],
      scope,
      support: claudeCliAdapter.support({
        host: "claude-code",
        localSource: true,
        mode: "native-plugin",
        role: "skill",
        scope,
      }),
    });
    await applyPlan(plan("project"), { exec, journalRoot: realA });
    expect(calls).toEqual([{ argv: op.argv, cwd: realA }]);
    calls = [];
    await expect(applyPlan(plan("user"), { exec, journalRoot: realB })).rejects.toThrow(
      "no project root was recorded",
    );
    expect(calls).toEqual([]);
  });
});

describe("rollback keeps what a kept registration needs", () => {
  const envelope = () => join(home, ".ai-skills/native/claude-code");
  const indexEntry = async (name: string) =>
    (
      JSON.parse(await readFile(join(envelope(), ".claude-plugin/marketplace.json"), "utf8")) as {
        plugins: Array<{ name: string; version: string }>;
      }
    ).plugins.find((entry) => entry.name === name);

  test.each([
    ["dry run", true],
    ["applied", false],
  ] as const)(
    "%s: a held plugin keeps its directory and index entry, created or found present",
    async (_, dryRun) => {
      // The project's legacy record holds `review` user-wide first; the user
      // install then finds the plugin already installed (not created by it).
      await legacyHolder(projectB);
      answer = (argv) =>
        argv[2] === "install"
          ? { status: 1, stderr: "plugin already installed", stdout: "" }
          : ok();
      await installClaude(USER, projectA);
      const kept = [
        join(envelope(), "review/.claude-plugin/plugin.json"),
        join(envelope(), "review/skills/lint/SKILL.md"),
        join(envelope(), "review/skills/test/SKILL.md"),
      ];
      const entry = await indexEntry("review");
      calls = [];
      const result = await rollbackGeneration({
        dryRun,
        env: { cwd: projectA, home },
        exec,
        scope: "global",
      });
      const touched = result.ops.flatMap((item) =>
        item.op.kind === "host-exec" ? [] : [item.op.path],
      );
      expect(touched.some((path) => path.startsWith(join(envelope(), "review/")))).toBe(false);
      expect(result.kept).toContainEqual(
        expect.stringContaining("serves a host registration another scope still records"),
      );
      expect(uninstalls()).toEqual([]);
      for (const path of kept) {
        expect(await exists(path)).toBe(true);
      }
      expect(await indexEntry("review")).toEqual(entry);
    },
  );

  test.each([
    ["dry run", true],
    ["applied", false],
  ] as const)(
    "%s: a multi-plugin update rolls back the plugin that is not held",
    async (_, dryRun) => {
      const env = { cwd: projectA, home };
      const one = {
        ...(await skillSources(bundleCatalog.groups.review.skills, join(root, "one/review"))),
        ...(await skillSources(bundleCatalog.groups["git-pr"].skills, join(root, "one/git-pr"))),
      };
      for (const bundle of ["review", "git-pr"] as const) {
        await install(
          { ...claude, ...USER, bundle, skills: bundleCatalog.groups[bundle].skills },
          forbidSkillsCli,
          undefined,
          env,
          { exec, sourceSkills: one, warn: () => {} },
        );
      }
      await legacyHolder(projectB);
      const before = { gitPr: await indexEntry("git-pr"), review: await indexEntry("review") };
      await editState("global", env, (plugins) => {
        for (const id of ["review", "git-pr"]) {
          plugins[id]!.version = "0.0.0-old";
          plugins[id]!.sha = "v0.0.0-old";
        }
      });
      const two = {
        ...(await skillSources(bundleCatalog.groups.review.skills, join(root, "two/review"))),
        ...(await skillSources(bundleCatalog.groups["git-pr"].skills, join(root, "two/git-pr"))),
      };
      await Bun.write(join(root, "two/review/lint/SKILL.md"), "# lint v2\n");
      await Bun.write(join(root, "two/git-pr/branch/SKILL.md"), "# branch v2\n");
      answer = (argv) =>
        argv[2] === "install"
          ? { status: 1, stderr: "plugin already installed", stdout: "" }
          : ok();
      await updateSkills(
        { agents: ["claude-code"], global: true, project: false, skills: [], yes: true },
        {
          exec,
          isInstalled: async () => true,
          lockEnvironment: env,
          sourceSkills: two,
          warn: () => {},
        },
      );
      const updated = { gitPr: await indexEntry("git-pr"), review: await indexEntry("review") };
      expect(updated.gitPr).not.toEqual(before.gitPr);
      expect(updated.review).not.toEqual(before.review);
      calls = [];
      const result = await rollbackGeneration({ dryRun, env, exec, scope: "global" });
      expect(uninstalls()).toEqual([]);
      const touched = result.ops.flatMap((item) =>
        item.op.kind === "host-exec" ? [] : [item.op.path],
      );
      expect(touched.some((path) => path.startsWith(join(envelope(), "review/")))).toBe(false);
      expect(touched).toContain(join(envelope(), "git-pr/skills/branch/SKILL.md"));
      if (dryRun) {
        return;
      }
      // git-pr is back to its earlier files and pin; review keeps the update.
      expect(await readFile(join(envelope(), "git-pr/skills/branch/SKILL.md"), "utf8")).toBe(
        "# branch\n",
      );
      expect(await indexEntry("git-pr")).toEqual(before.gitPr);
      expect(await readFile(join(envelope(), "review/skills/lint/SKILL.md"), "utf8")).toContain(
        "# lint v2",
      );
      expect(await indexEntry("review")).toEqual(updated.review);
    },
  );
});

describe("directory-bound Copilot names", () => {
  test("two homes never share a derived marketplace name", async () => {
    const other = join(root, "other-home");
    await mkdir(other);
    const sources = await skillSources(["lint", "test"], join(root, "one/skills"));
    for (const at of [home, other]) {
      await install(
        { ...claude, ...USER, agents: ["copilot"] },
        forbidSkillsCli,
        undefined,
        { cwd: projectA, home: at },
        { exec, sourceSkills: sources, warn: () => {} },
      );
    }
    const plugins = calls
      .map((call) => call.argv)
      .filter((argv) => argv[2] === "install")
      .map((argv) => argv[3]);
    expect(plugins).toHaveLength(2);
    expect(plugins[0]).not.toBe(plugins[1]);
    const otherName = envelopeTarget("copilot", "user", {
      home: other,
      realHome: await realpath(other),
    }).marketplace;
    expect(plugins[1]).toBe(`review@${otherName}`);
  });

  test("an explicit legacy `ai-skills` marketplace is refused like an omitted one", async () => {
    await writeLegacyLock(
      {
        ...legacyLock("global"),
        plugins: {
          review: {
            ...legacyLock("global").plugins.review,
            agents: {
              copilot: {
                ...legacyRecord,
                hostScope: "user",
                marketplace: "ai-skills",
                root: "cli:copilot",
              },
            },
            version: "0.0.0-old",
          },
        },
      },
      { cwd: projectA, home },
    );
    await expect(
      updateSkills(
        { agents: ["copilot"], global: true, project: false, skills: [], yes: true },
        { exec, isInstalled: async () => true, lockEnvironment: { cwd: projectA, home } },
      ),
    ).rejects.toThrow("Run `sk remove --bundle review --scope user -a copilot -y`");
    expect(calls).toEqual([]);
    expect(await exists(join(home, ".ai-skills/state"))).toBe(false);
  });
});

describe("native update pins", () => {
  test("receipt, plugin manifest and marketplace index carry the refreshed digest", async () => {
    const one = await skillSources(["lint", "test"], join(root, "one/skills"));
    await install(
      { ...claude, ...USER, agents: ["copilot"] },
      forbidSkillsCli,
      undefined,
      { cwd: projectA, home },
      { exec, sourceSkills: one, warn: () => {} },
    );
    const env = { cwd: projectA, home };
    const before = (await readState("global", env)).plugins.review!.agents.copilot!.digest!;
    await editState("global", env, (plugins) => {
      plugins.review!.version = "0.0.0-old";
      plugins.review!.sha = "v0.0.0-old";
    });
    // The update refreshes the whole bundle.
    const two = await skillSources(bundleCatalog.groups.review.skills, join(root, "two/skills"));
    await Bun.write(two.lint! + "/SKILL.md", "# lint, refreshed\n");
    const result = await updateSkills(
      { agents: ["copilot"], global: true, project: false, skills: [], yes: true },
      {
        exec,
        isInstalled: async () => true,
        lockEnvironment: env,
        sourceSkills: two,
        warn: () => {},
      },
    );
    expect(result.updated).toEqual(["review"]);
    const after = (await readState("global", env)).plugins.review!.agents.copilot!.digest!;
    expect(after).not.toBe(before);
    const pinned = `${getPackageVersion()}+sha256.${after.slice(7, 19)}`;
    const envelope = envelopeTarget("copilot", "user", { home, realHome }).root;
    const plugin = JSON.parse(
      await readFile(join(envelope, "review/.claude-plugin/plugin.json"), "utf8"),
    );
    const index = JSON.parse(
      await readFile(join(envelope, ".claude-plugin/marketplace.json"), "utf8"),
    );
    expect(plugin.version).toBe(pinned);
    expect(index.plugins.find((entry: { name: string }) => entry.name === "review").version).toBe(
      pinned,
    );
  });
});

describe("migration commands", () => {
  const commands = (message: string) =>
    [...message.matchAll(/`(sk [^`]+)`/g)].map((match) => match[1]!.split(" ").slice(1));

  test("the printed remove and reinstall commands parse in the real CLI", async () => {
    const entry = legacyLock("project", {
      codex: { files: { "lint/SKILL.md": "x" }, projector: "explode" as const, root: "/x" },
    }).plugins.review;
    const message = (await nativeRecordRefusal("review", "claude-code", entry, "project"))!;
    // Remove is bundle-wide: every host that has it here is named and restored.
    expect(message).toContain("this removes it from every host here: claude-code, codex");
    const [remove, reinstall] = commands(message);
    const removed = parseArguments(remove!);
    expect(removed.command).toBe("remove");
    expect(removed.options).toMatchObject({ project: true, skills: ["review"], yes: true });
    expect(removed.options.agents).toEqual(["claude-code", "codex"]);
    const restored = parseArguments(reinstall!);
    expect(restored.command).toBe("install");
    expect(restored.options).toMatchObject({ bundle: "review", project: true, yes: true });
    expect(restored.options.agents).toEqual(["claude-code", "codex"]);
  });

  test("the user-scope Copilot command parses too", async () => {
    const entry = legacyLock("global", {
      copilot: { ...legacyRecord, root: "cli:copilot" },
    }).plugins.review;
    delete (entry.agents as Record<string, unknown>)["claude-code"];
    const message = (await nativeRecordRefusal("review", "copilot", entry, "user"))!;
    for (const argv of commands(message)) {
      expect(parseArguments(argv).options).toMatchObject({
        global: true,
        skills: expect.anything(),
      });
    }
  });
});

describe("fail-closed ownership reads", () => {
  test.each([
    ["a dangling user receipt", "user-receipt"],
    ["a dangling sibling project lock", "project-lock"],
    ["a dangling projects link", "projects-link"],
    ["a projects file", "projects-file"],
  ] as const)("%s keeps the user registration with a warning", async (_, kind) => {
    const state = join(home, ".ai-skills/state");
    let scope: typeof USER | typeof PROJECT = USER;
    if (kind === "user-receipt") {
      // Removing a legacy project record reads the global state as a sibling.
      await installClaude(USER, projectB);
      await writeLegacyLock(legacyLock("project"), { cwd: projectA, home });
      await rename(join(state, "user/receipt.json"), join(root, "receipt-aside.json"));
      await symlink(join(root, "missing.json"), join(state, "user/receipt.json"));
      scope = PROJECT;
    } else {
      await installClaude(USER, projectA);
      if (kind === "project-lock") {
        await symlink(join(root, "missing-lock.json"), join(projectA, "ai-skills-lock.json"));
      } else if (kind === "projects-link") {
        await symlink(join(root, "missing-dir"), join(state, "projects"));
      } else {
        await Bun.write(join(state, "projects"), "not a directory\n");
      }
    }
    calls = [];
    const warnings: string[] = [];
    await remove(scope, projectA, (message) => warnings.push(message));
    expect(uninstalls()).toEqual([]);
    expect(
      warnings.some((message) => message.includes("keeping the claude-code registration")),
    ).toBe(true);
  });
});

describe("multi-bundle preflight", () => {
  test("a refusal the initial state reveals stops before the first bundle runs", async () => {
    await writeLegacyLock(legacyLock("project"), { cwd: projectA, home });
    const bin = join(root, "bin");
    await mkdir(bin);
    const log = join(root, "claude.log");
    await Bun.write(join(bin, "claude"), `#!/bin/sh\necho "$@" >> "${log}"\necho ok\n`);
    await chmod(join(bin, "claude"), 0o755);
    const child = Bun.spawn(
      [
        process.execPath,
        join(PACKAGE_ROOT, "test/fixtures/run-cli.ts"),
        "install",
        "--bundle",
        "git-pr",
        "--bundle",
        "review",
        "--mode",
        "native-plugin",
        "--scope",
        "project",
        "-a",
        "claude-code",
        "-y",
      ],
      {
        cwd: projectA,
        env: {
          ...process.env,
          AI_SKILLS_NO_UPDATE_CHECK: "1",
          AI_SKILLS_STATE_DIR: join(home, ".ai-skills/state"),
          HOME: home,
          PATH: `${bin}:${process.env.PATH}`,
        },
        stderr: "pipe",
        stdout: "pipe",
      },
    );
    const stderr = await new Response(child.stderr).text();
    expect(await child.exited).not.toBe(0);
    expect(stderr).toContain('run "sk update" to migrate');
    expect(stderr).not.toContain("after completing: git-pr");
    expect(await exists(log)).toBe(false);
    expect(await exists(join(home, ".ai-skills/state"))).toBe(false);
  });
});

describe("round 4", () => {
  test("a pinned root always carries the identity its validation read", async () => {
    const pinned = await pinnedExecRoot(realA);
    const info = await lstat(realA);
    expect(pinned).toEqual({ cwd: realA, identity: `${info.dev}:${info.ino}` });
    await expect(pinnedExecRoot(join(root, "missing"))).rejects.toThrow("missing");
  });

  test("doctor project cleanup needs the session's pinned root, never a resolved path", async () => {
    // A was replaced by a link to B: a fallback that resolved the path would run in B.
    await rename(projectA, join(root, "a-moved"));
    await symlink(projectB, projectA);
    const record = { ...legacyRecord, hostScope: "project" as const };
    await expect(
      removeLockedAgentProjection(
        "review",
        {
          agents: { "claude-code": record },
          installedAt: "2026-07-10T16:00:00.000Z",
          projector: "native",
          repo: "lgtm-hq/ai-skills",
          sha: "v0.0.0-dev",
          vendor: "lgtm-hq",
          version: "0.0.0-dev",
        },
        "claude-code",
        { exec, lockEnvironment: { cwd: projectA, home }, scope: "project", warn: () => {} },
      ),
    ).rejects.toThrow("project cleanup needs the project root its state session validated");
    expect(calls).toEqual([]);
  });

  test("a repointed ~/.ai-skills/native gives Copilot another marketplace name", async () => {
    const one = join(root, "native-one");
    const two = join(root, "native-two");
    await mkdir(one);
    await mkdir(two);
    await mkdir(join(home, ".ai-skills"), { recursive: true });
    const sources = await skillSources(["lint"], join(root, "src"));
    const name = async () => {
      const plan = await copilotCliAdapter.plan({
        env: { cwd: projectA, home },
        fs: nodeReadOnlyFs,
        host: "copilot",
        kept: {
          description: "Review",
          pluginId: "review",
          skills: [{ name: "lint", source: sources.lint! }],
          version: "1.0.0",
        },
        mode: "native-plugin",
        owned: [],
        role: "skill",
        scope: "user",
      });
      return plan.registration!.marketplace;
    };
    await symlink(one, join(home, ".ai-skills/native"));
    const first = await name();
    await rm(join(home, ".ai-skills/native"));
    await symlink(two, join(home, ".ai-skills/native"));
    const second = await name();
    expect(first).not.toBe(second);
  });

  test("a manifest-only change (the description) produces a new content pin", async () => {
    const sources = await skillSources(["lint"], join(root, "src"));
    const pin = async (description: string) =>
      (
        await claudeCliAdapter.plan({
          env: { cwd: projectA, home },
          fs: nodeReadOnlyFs,
          host: "claude-code",
          kept: {
            description,
            pluginId: "review",
            skills: [{ name: "lint", source: sources.lint! }],
            version: "1.0.0",
          },
          mode: "native-plugin",
          owned: [],
          role: "skill",
          scope: "user",
        })
      ).registration!.digest;
    expect(await pin("Review")).not.toBe(await pin("Review, reworded"));
  });

  test("a multi-plugin update leaves every pin consistent in the shared index", async () => {
    const env = { cwd: projectA, home };
    const one = {
      ...(await skillSources(bundleCatalog.groups.review.skills, join(root, "one/review"))),
      ...(await skillSources(bundleCatalog.groups["git-pr"].skills, join(root, "one/git-pr"))),
    };
    for (const bundle of ["review", "git-pr"] as const) {
      await install(
        {
          ...claude,
          ...USER,
          agents: ["copilot"],
          bundle,
          skills: bundleCatalog.groups[bundle].skills,
        },
        forbidSkillsCli,
        undefined,
        env,
        { exec, sourceSkills: one, warn: () => {} },
      );
    }
    await editState("global", env, (plugins) => {
      for (const id of ["review", "git-pr"]) {
        plugins[id]!.version = "0.0.0-old";
        plugins[id]!.sha = "v0.0.0-old";
      }
    });
    const two = {
      ...(await skillSources(bundleCatalog.groups.review.skills, join(root, "two/review"))),
      ...(await skillSources(bundleCatalog.groups["git-pr"].skills, join(root, "two/git-pr"))),
    };
    await Bun.write(join(root, "two/review/lint/SKILL.md"), "# lint v2\n");
    await Bun.write(join(root, "two/git-pr/branch/SKILL.md"), "# branch v2\n");
    const result = await updateSkills(
      { agents: ["copilot"], global: true, project: false, skills: [], yes: true },
      {
        exec,
        isInstalled: async () => true,
        lockEnvironment: env,
        sourceSkills: two,
        warn: () => {},
      },
    );
    expect(result.updated.sort()).toEqual(["git-pr", "review"]);
    const envelope = envelopeTarget("copilot", "user", { home, realHome }).root;
    const index = JSON.parse(
      await readFile(join(envelope, ".claude-plugin/marketplace.json"), "utf8"),
    ) as { plugins: Array<{ name: string; version: string }> };
    const state = await readState("global", env);
    for (const id of ["review", "git-pr"]) {
      const digest = state.plugins[id]!.agents.copilot!.digest!;
      const pinned = `${getPackageVersion()}+sha256.${digest.slice(7, 19)}`;
      const plugin = JSON.parse(
        await readFile(join(envelope, id, ".claude-plugin/plugin.json"), "utf8"),
      );
      expect(plugin.version).toBe(pinned);
      expect(index.plugins.find((entry) => entry.name === id)?.version).toBe(pinned);
    }
  });

  test("a legacy single-skill record is pointed at the bundle that really reinstalls it", async () => {
    const entry = {
      ...legacyLock("project").plugins.review,
      agents: { "claude-code": { ...legacyRecord } },
    };
    const message = (await nativeRecordRefusal("lint", "claude-code", entry, "project"))!;
    expect(message).toContain("`lint` is not a catalog bundle of its own");
    const commands = [...message.matchAll(/`(sk [^`]+)`/g)].map((match) =>
      match[1]!.split(" ").slice(1),
    );
    expect(commands).toHaveLength(2);
    expect(parseArguments(commands[0]!).options.skills).toEqual(["lint"]);
    const restore = parseArguments(commands[1]!);
    expect(restore.options.bundle).toBe("review");
    // The printed reinstall resolves in the catalog (no "Unknown bundle").
    await expect(batchesFromCliOptions(restore.options)).resolves.toHaveLength(1);
    // Nothing in the catalog ships an unknown ID: removal is not presented as reversible.
    const orphan = (await nativeRecordRefusal("no-such-skill", "claude-code", entry, "project"))!;
    expect(orphan).toContain("nothing reinstalls it");
    expect(orphan).not.toContain("sk install");
  });
});

describe("round 5", () => {
  /** A ReadOnlyFs that fails `method` on `path` with `code`. */
  const failing = (method: "lstat" | "realpath", path: string, code: string): ReadOnlyFs =>
    ({
      ...nodeReadOnlyFs,
      [method]: async (target: string) => {
        if (target === path) {
          throw Object.assign(new Error(`${code}: ${target}`), { code });
        }
        return (nodeReadOnlyFs[method] as (value: string) => Promise<unknown>)(target);
      },
    }) as ReadOnlyFs;

  async function planClaude(scope: "user" | "project", fs: ReadOnlyFs = nodeReadOnlyFs) {
    const sources = await skillSources(["lint"], join(root, "src"));
    return (scope === "user" ? copilotCliAdapter : claudeCliAdapter).plan({
      env: { cwd: projectA, home },
      fs,
      host: scope === "user" ? "copilot" : "claude-code",
      kept: {
        description: "Review",
        pluginId: "review",
        skills: [{ name: "lint", source: sources.lint! }],
        version: "1.0.0",
      },
      mode: "native-plugin",
      owned: [],
      role: "skill",
      scope,
    });
  }

  test("a project install swapped mid-planning never runs in the other project", async () => {
    await mkdir(join(projectA, ".git"));
    const moved = join(root, "a-moved");
    let swapped = false;
    const git = async (args: string[]) => {
      if (!swapped) {
        // The session has pinned A; swap it for a link to B before planning.
        swapped = true;
        await rename(projectA, moved);
        await symlink(projectB, projectA);
      }
      if (args.includes("--show-toplevel")) {
        return `${realA}\n`;
      }
      if (args.includes("--git-path")) {
        return `${join(realA, ".git/info/exclude")}\n`;
      }
      if (args.includes("worktree")) {
        return `worktree ${realA}\n`;
      }
      return "";
    };
    await expect(
      install(
        { ...claude, ...PROJECT },
        forbidSkillsCli,
        undefined,
        { cwd: projectA, home },
        { exec, git, warn: () => {} },
      ),
    ).rejects.toThrow();
    expect(swapped).toBe(true);
    expect(calls.some((call) => call.cwd === realB)).toBe(false);
  });

  test("an adapter that cannot read the project root's identity refuses the plan", async () => {
    await expect(planClaude("project", failing("lstat", realA, "EIO"))).rejects.toThrow("EIO");
  });

  test("a root without a pinned identity is refused by every caller", async () => {
    await expect(
      runHostCommand(exec, ["claude", "plugin", "uninstall", "x@y"], { cwd: realA }),
    ).rejects.toThrow("no pinned identity");
    await expect(
      removeLockedAgentProjection(
        "review",
        {
          agents: { "claude-code": { ...legacyRecord, hostScope: "project" as const } },
          installedAt: "2026-07-10T16:00:00.000Z",
          projector: "native",
          repo: "lgtm-hq/ai-skills",
          sha: "v0.0.0-dev",
          vendor: "lgtm-hq",
          version: "0.0.0-dev",
        },
        "claude-code",
        {
          exec,
          lockEnvironment: { cwd: projectA, home },
          projectRoot: { cwd: realA } as PinnedRoot,
          scope: "project",
          warn: () => {},
        },
      ),
    ).rejects.toThrow("no pinned identity");
    expect(calls).toEqual([]);
  });

  test("the trampoline binds the command to the pinned directory, even across a swap", async () => {
    const bin = join(root, "bin");
    await mkdir(bin);
    const log = join(root, "pwd.log");
    await Bun.write(join(bin, "claude"), `#!/bin/sh\npwd -P >> "${log}"\necho ok\n`);
    await chmod(join(bin, "claude"), 0o755);
    const saved = process.env.PATH;
    process.env.PATH = `${bin}:${saved}`;
    try {
      const pinned = await pinnedExecRoot(realA);
      const ran = await runHostCommand(spawnExec, ["claude", "plugin", "list"], pinned);
      expect(ran.status).toBe(0);
      expect((await readFile(log, "utf8")).trim()).toBe(realA);
      await rm(log);
      // Swap the root right at the exec boundary, after every path check.
      const swapping: typeof spawnExec = async (command, args, options) => {
        await rename(realA, join(root, "a-moved"));
        await mkdir(realA);
        return spawnExec(command, args, options);
      };
      const refused = await runHostCommand(swapping, ["claude", "plugin", "list"], pinned);
      expect(refused.status).toBe(97);
      expect(refused.stderr).toContain("not the validated project root");
      expect(await exists(log)).toBe(false);
    } finally {
      process.env.PATH = saved;
    }
  });

  test.each([
    ["successful", ok],
    [
      "already installed",
      (argv: string[]) =>
        argv[2] === "install"
          ? { status: 1, stderr: "plugin already installed", stdout: "" }
          : ok(),
    ],
  ] as const)(
    "rollback with %s host replies leaves a receipt that matches what it kept",
    async (_, reply) => {
      const env = { cwd: projectA, home };
      const one = {
        ...(await skillSources(bundleCatalog.groups.review.skills, join(root, "one/review"))),
        ...(await skillSources(bundleCatalog.groups["git-pr"].skills, join(root, "one/git-pr"))),
      };
      for (const bundle of ["review", "git-pr"] as const) {
        await install(
          { ...claude, ...USER, bundle, skills: bundleCatalog.groups[bundle].skills },
          forbidSkillsCli,
          undefined,
          env,
          { exec, sourceSkills: one, warn: () => {} },
        );
      }
      await legacyHolder(projectB);
      await editState("global", env, (plugins) => {
        for (const id of ["review", "git-pr"]) {
          plugins[id]!.version = "0.0.0-old";
          plugins[id]!.sha = "v0.0.0-old";
        }
      });
      const two = {
        ...(await skillSources(bundleCatalog.groups.review.skills, join(root, "two/review"))),
        ...(await skillSources(bundleCatalog.groups["git-pr"].skills, join(root, "two/git-pr"))),
      };
      await Bun.write(join(root, "two/review/lint/SKILL.md"), "# lint v2\n");
      await Bun.write(join(root, "two/git-pr/branch/SKILL.md"), "# branch v2\n");
      answer = reply;
      await updateSkills(
        { agents: ["claude-code"], global: true, project: false, skills: [], yes: true },
        {
          exec,
          isInstalled: async () => true,
          lockEnvironment: env,
          sourceSkills: two,
          warn: () => {},
        },
      );
      calls = [];
      await rollbackGeneration({ env, exec, scope: "global" });
      // No registration the restored receipt still records is uninstalled.
      expect(uninstalls()).toEqual([]);
      const envelope = join(home, ".ai-skills/native/claude-code");
      const receipt = (await readReceipt("global", env))!;
      for (const id of ["review", "git-pr"]) {
        const digest = receipt.plugins[id]!.agents["claude-code"]!.digest!;
        const plugin = JSON.parse(
          await readFile(join(envelope, id, ".claude-plugin/plugin.json"), "utf8"),
        );
        expect(plugin.version).toContain(`+sha256.${digest.slice(7, 19)}`);
      }
      for (const path of [
        join(envelope, "review/skills/lint/SKILL.md"),
        join(envelope, ".claude-plugin/marketplace.json"),
      ]) {
        expect(receipt.paths[path]?.hash).toBe(await hashFile(path));
      }
    },
  );

  test("a moved envelope refuses the update instead of orphaning the old registration", async () => {
    const env = { cwd: projectA, home };
    const one = join(root, "native-one");
    const two = join(root, "native-two");
    await mkdir(one);
    await mkdir(two);
    await mkdir(join(home, ".ai-skills"), { recursive: true });
    await symlink(one, join(home, ".ai-skills/native"));
    const sources = await skillSources(bundleCatalog.groups.review.skills, join(root, "src"));
    await install({ ...claude, ...USER, agents: ["copilot"] }, forbidSkillsCli, undefined, env, {
      exec,
      sourceSkills: sources,
      warn: () => {},
    });
    const recorded = (await readState("global", env)).plugins.review!.agents.copilot!.marketplace!;
    await rm(join(home, ".ai-skills/native"));
    await symlink(two, join(home, ".ai-skills/native"));
    await editState("global", env, (plugins) => {
      plugins.review!.version = "0.0.0-old";
      plugins.review!.sha = "v0.0.0-old";
    });
    calls = [];
    await expect(
      updateSkills(
        { agents: ["copilot"], global: true, project: false, skills: [], yes: true },
        {
          exec,
          isInstalled: async () => true,
          lockEnvironment: env,
          sourceSkills: sources,
          warn: () => {},
        },
      ),
    ).rejects.toThrow(
      `registered from the marketplace "${recorded}", but its envelope now resolves`,
    );
    expect(calls).toEqual([]);
    // Remove still finds and uninstalls the recorded registration.
    await remove(USER, projectA, () => {}, ["copilot"]);
    expect(uninstalls().map((call) => call.argv)).toEqual([
      ["copilot", "plugin", "uninstall", `review@${recorded}`],
    ]);
  });

  test("canonical paths climb only past missing components", async () => {
    const native = join(home, ".ai-skills/native");
    await expect(planClaude("user", failing("realpath", native, "EIO"))).rejects.toThrow("EIO");
    await mkdir(join(home, ".ai-skills"), { recursive: true });
    await symlink(join(root, "nowhere"), native);
    await expect(planClaude("user")).rejects.toThrow("dangling link");
  });

  test("a derived marketplace registers its canonical path and refuses an unverified collision", async () => {
    const env = { cwd: projectA, home };
    const sources = await skillSources(bundleCatalog.groups.review.skills, join(root, "src"));
    answer = (argv) =>
      argv[3] === "add" ? { status: 1, stderr: "marketplace already exists", stdout: "" } : ok();
    await expect(
      install({ ...claude, ...USER, agents: ["copilot"] }, forbidSkillsCli, undefined, env, {
        exec,
        sourceSkills: sources,
        warn: () => {},
      }),
    ).rejects.toThrow("refused: the host already has a marketplace of this name");
    expect(calls.map((call) => call.argv[4])).toEqual([
      await canonicalPath(nodeReadOnlyFs, join(home, ".ai-skills/native/copilot")),
    ]);
    // A registration the receipt records is verified: a second plugin reuses it.
    answer = ok;
    await install({ ...claude, ...USER, agents: ["copilot"] }, forbidSkillsCli, undefined, env, {
      exec,
      sourceSkills: sources,
      warn: () => {},
    });
    answer = (argv) =>
      argv[3] === "add" ? { status: 1, stderr: "marketplace already exists", stdout: "" } : ok();
    const gitPr = await skillSources(bundleCatalog.groups["git-pr"].skills, join(root, "git-pr"));
    await install(
      {
        ...claude,
        ...USER,
        agents: ["copilot"],
        bundle: "git-pr",
        skills: bundleCatalog.groups["git-pr"].skills,
      },
      forbidSkillsCli,
      undefined,
      env,
      { exec, sourceSkills: gitPr, warn: () => {} },
    );
    expect((await readState("global", env)).plugins["git-pr"]).toBeDefined();
  });

  test("a retired vendor plugin gets a warning, never a reinstall that would fail", async () => {
    const entry = {
      ...legacyLock("project").plugins.review,
      agents: { "claude-code": { ...legacyRecord } },
      vendor: "anthropics-claude-code",
    };
    const message = (await nativeRecordRefusal(
      "claude-opus-4-5-migration",
      "claude-code",
      entry,
      "project",
    ))!;
    expect(message).toContain("is retired");
    expect(message).toContain("nothing reinstalls it");
    expect(message).not.toContain("sk install");
  });
});

describe("round 6", () => {
  const exists = (argv: string[]) =>
    argv[3] === "add" ? { status: 1, stderr: "Marketplace already exists", stdout: "" } : ok();

  test("recovery accepts its own interrupted marketplace add answering status 1", async () => {
    const sources = await skillSources(bundleCatalog.groups.review.skills, join(root, "src"));
    const child = Bun.spawn(
      [
        process.execPath,
        join(PACKAGE_ROOT, "test/fixtures/copilot-crash-child.ts"),
        JSON.stringify({ cwd: projectA, home, sources }),
      ],
      { env: { ...process.env, AI_SKILLS_NO_UPDATE_CHECK: "1" }, stderr: "pipe", stdout: "pipe" },
    );
    expect(await child.exited).not.toBe(0);
    expect(child.signalCode).toBe("SIGKILL");
    answer = exists;
    const lines = await recoverState({ cwd: projectA, home }, { exec });
    expect(lines.some((line) => line.includes("rolled-forward"))).toBe(true);
    const record = (await readState("global", { cwd: projectA, home })).plugins.review?.agents
      .copilot;
    expect(record?.projector).toBe("native");
    expect(calls.some((call) => call.argv[2] === "install")).toBe(true);
  });

  test("a resumed add keeps its proof when the recovered install then compensates", async () => {
    const env = { cwd: projectA, home };
    const sources = await skillSources(bundleCatalog.groups.review.skills, join(root, "src"));
    // Crash right after the host add, before the journal saw its answer.
    const child = Bun.spawn(
      [
        process.execPath,
        join(PACKAGE_ROOT, "test/fixtures/copilot-crash-child.ts"),
        JSON.stringify({ cwd: projectA, home, killIn: "exec", sources }),
      ],
      { env: { ...process.env, AI_SKILLS_NO_UPDATE_CHECK: "1" }, stderr: "pipe", stdout: "pipe" },
    );
    expect(await child.exited).not.toBe(0);
    // Recovery resumes the add (the host says it exists), then the plugin
    // install fails and the transaction compensates.
    answer = (argv) =>
      argv[3] === "add"
        ? { status: 1, stderr: "Marketplace already exists", stdout: "" }
        : argv[2] === "install"
          ? { status: 1, stderr: "network error", stdout: "" }
          : ok();
    const lines = await recoverState(env, { exec });
    expect(lines.some((line) => line.includes("rolled-forward"))).toBe(false);
    expect((await readState("global", env)).plugins.review).toBeUndefined();
    // The retry meets "already exists" and still recognizes the add as its own.
    answer = exists;
    await install({ ...claude, ...USER, agents: ["copilot"] }, forbidSkillsCli, undefined, env, {
      exec,
      sourceSkills: sources,
      warn: () => {},
    });
    expect((await readState("global", env)).plugins.review?.agents.copilot?.projector).toBe(
      "native",
    );
  });

  test("a failed install keeps proof of its irreversible marketplace add for the retry", async () => {
    const env = { cwd: projectA, home };
    const sources = await skillSources(bundleCatalog.groups.review.skills, join(root, "src"));
    const copilot = () =>
      install({ ...claude, ...USER, agents: ["copilot"] }, forbidSkillsCli, undefined, env, {
        exec,
        sourceSkills: sources,
        warn: () => {},
      });
    // The add lands on the host, then the plugin install fails: compensation
    // discards the transaction, but the add cannot be undone.
    answer = (argv) =>
      argv[2] === "install" ? { status: 1, stderr: "network error", stdout: "" } : ok();
    await expect(copilot()).rejects.toThrow("network error");
    expect((await readState("global", env)).plugins.review).toBeUndefined();
    // The retry meets "already exists" for that add and recognizes it as its own.
    answer = exists;
    await copilot();
    expect((await readState("global", env)).plugins.review?.agents.copilot?.projector).toBe(
      "native",
    );
  });
});

describe("round 8", () => {
  test.each([
    ["a symlinked marketplaces.json", "file"],
    ["a symlinked scope directory", "dir"],
  ] as const)(
    "%s is no proof: a fresh collision is refused and no plugin installs",
    async (_, kind) => {
      const env = { cwd: projectA, home };
      const sources = await skillSources(bundleCatalog.groups.review.skills, join(root, "src"));
      const native = join(home, ".ai-skills/native/copilot");
      const forged = [
        ["copilot", "plugin", "marketplace", "add", await canonicalPath(nodeReadOnlyFs, native)],
      ];
      const state = join(home, ".ai-skills/state");
      const outside = join(root, "outside");
      await mkdir(outside, { recursive: true });
      await Bun.write(join(outside, "marketplaces.json"), JSON.stringify(forged));
      if (kind === "file") {
        await mkdir(join(state, "user"), { recursive: true });
        await symlink(join(outside, "marketplaces.json"), join(state, "user/marketplaces.json"));
      } else {
        await mkdir(state, { recursive: true });
        await symlink(outside, join(state, "user"));
      }
      answer = (argv) =>
        argv[3] === "add" ? { status: 1, stderr: "Marketplace already exists", stdout: "" } : ok();
      const warnings: string[] = [];
      await expect(
        install({ ...claude, ...USER, agents: ["copilot"] }, forbidSkillsCli, undefined, env, {
          exec,
          sourceSkills: sources,
          warn: (message) => warnings.push(message),
        }),
      ).rejects.toThrow();
      expect(calls.some((call) => call.argv[2] === "install")).toBe(false);
      if (kind === "file") {
        expect(
          warnings.some((message) => message.includes("ignoring the marketplace add record")),
        ).toBe(true);
      }
    },
  );
});

test("Claude removal transfers the shared marketplace and rollback restores both plugins", async () => {
  const env = { cwd: projectA, home };
  for (const bundle of ["review", "git-pr"] as const) {
    const skills = bundleCatalog.groups[bundle].skills;
    const sourceSkills = await skillSources(skills, join(root, bundle));
    await install({ ...claude, ...USER, bundle, skills }, forbidSkillsCli, undefined, env, {
      exec,
      sourceSkills,
      warn: () => {},
    });
  }
  const envelope = envelopeTarget("claude-code", "user", { home, realHome }).root;
  const path = join(envelope, ".claude-plugin/marketplace.json");
  const original = await readFile(path, "utf8");
  const remove = (skills: string[]) =>
    removeSkills({ ...USER, agents: [], skills, yes: true }, { exec, lockEnvironment: env });
  await remove(["git-pr"]);
  const remaining = JSON.parse(await readFile(path, "utf8"));
  expect(remaining.plugins.map((entry: { name: string }) => entry.name)).toEqual(["review"]);
  expect((await readReceipt("global", env))!.paths[path]?.owner).toBe("review");
  await rollbackGeneration({ scope: "global", env, exec });
  expect(await readFile(path, "utf8")).toBe(original);
  await remove([]);
  await expect(access(path)).rejects.toThrow("ENOENT");
});

test("linked native root permits review lifecycle but refuses links beneath it", async () => {
  const target = join(root, "elsewhere-native");
  await mkdir(target);
  await mkdir(join(home, ".ai-skills"));
  await symlink(target, join(home, ".ai-skills/native"));
  const plugin = join(target, "claude-code/review");
  await installClaude(USER, projectA);
  await installClaude(USER, projectA, ["lint"]);
  expect(await exists(join(plugin, "skills/lint/SKILL.md"))).toBe(true);
  await rename(plugin, join(root, "moved"));
  await symlink(join(root, "moved"), plugin);
  await expect(remove(USER, projectA)).rejects.toThrow("symlinked directory");
  expect(uninstalls()).toEqual([]);
  await rm(plugin);
  await rename(join(root, "moved"), plugin);
  // A pre-fix receipt uses the logical spelling of the linked root.
  const env = { home, cwd: projectA };
  const old = (await readReceipt("global", env))!;
  const resolved = await realpath(target);
  old.paths = Object.fromEntries(
    Object.entries(old.paths).map(([path, owned]) => [
      join(home, ".ai-skills/native", relative(resolved, path)),
      owned,
    ]),
  );
  await writeReceipt(old, env);
  await remove(USER, projectA);
  expect(await exists(plugin)).toBe(false);
  expect((await readReceipt("global", { home, cwd: projectA }))!.paths).toEqual({});
  await installClaude(USER, projectA);
  expect(await exists(join(plugin, "skills/test/SKILL.md"))).toBe(true);
});
