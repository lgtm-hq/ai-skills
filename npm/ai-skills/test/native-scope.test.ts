import { afterEach, beforeEach, describe, expect, test } from "bun:test";
import { mkdir, mkdtemp, readdir, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { removeLockedAgentProjection } from "../lib/doctor.ts";
import { removeSkills } from "../lib/gateway-commands.ts";
import { install } from "../lib/install.ts";
import { arePluginEntriesValid } from "../lib/lockfile.ts";
import { editState, readState, writeLegacyLock } from "./fixtures/state.ts";

/**
 * #584: native adapters honor the requested scope or refuse it before any
 * operation, record the host scope, and reuse it on remove.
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

let root: string;
let home: string;
let projectA: string;
let projectB: string;
let calls: string[][];

const exec = async (command: string, args: string[]) => {
  calls.push([command, ...args]);
  return { status: 0, stderr: "", stdout: "ok" };
};
const forbidSkillsCli = async () => {
  throw new Error("the skills CLI must not run");
};

beforeEach(async () => {
  root = await mkdtemp(join(tmpdir(), "ai-skills-native-scope-"));
  home = join(root, "home");
  projectA = join(root, "a");
  projectB = join(root, "b");
  for (const dir of [home, projectA, projectB]) {
    await mkdir(dir, { recursive: true });
  }
  calls = [];
});

afterEach(async () => rm(root, { force: true, recursive: true }));

function installClaude(scope: typeof PROJECT | typeof USER, cwd: string) {
  return install(
    { ...claude, ...scope },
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
) {
  return removeSkills(
    { agents: ["claude-code"], skills: [], yes: true, ...scope },
    { exec, lockEnvironment: { cwd, home }, run: forbidSkillsCli, warn },
  );
}

const uninstalls = () => calls.filter((call) => call.includes("uninstall"));

/** Legacy `cli:claude-code` record (no host scope) for the review plugin. */
const legacyRecord = {
  files: { "lint/SKILL.md": "" },
  projector: "native" as const,
  root: "cli:claude-code",
};

function legacyLock(scope: "global" | "project") {
  return {
    gatewayVersion: "0.0.0-dev",
    plugins: {
      review: {
        agents: { "claude-code": legacyRecord },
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

describe("Claude Code host scope", () => {
  test("a project install registers at project scope and records it", async () => {
    await installClaude(PROJECT, projectA);
    const add = calls.find((call) => call.includes("marketplace"));
    expect(add?.slice(-2)).toEqual(["--scope", "project"]);
    expect(calls.find((call) => call[2] === "install")).toEqual([
      "claude",
      "plugin",
      "install",
      "review@ai-skills",
      "--scope",
      "project",
    ]);
    const state = await readState("project", { cwd: projectA, home });
    expect(state.plugins.review.agents["claude-code"]).toMatchObject({
      hostScope: "project",
      root: "cli:claude-code",
      scope: "project",
    });
  });

  test("a user install records user scope", async () => {
    await installClaude(USER, projectA);
    expect(calls.find((call) => call[2] === "install")?.slice(-2)).toEqual(["--scope", "user"]);
    const state = await readState("global", { cwd: projectA, home });
    expect(state.plugins.review.agents["claude-code"]?.hostScope).toBe("user");
  });

  test("remove reuses the recorded project scope, whatever the user scope holds", async () => {
    // The user-scoped registration is a different one: it never blocks this remove.
    await installClaude(USER, projectA);
    await installClaude(PROJECT, projectA);
    calls = [];
    await remove(PROJECT, projectA);
    expect(uninstalls()).toEqual([
      ["claude", "plugin", "uninstall", "review@ai-skills", "--scope", "project"],
    ]);
  });

  test("a legacy record with no host scope is removed at user scope", async () => {
    await writeLegacyLock(legacyLock("project"), { cwd: projectA, home });
    await remove(PROJECT, projectA);
    expect(uninstalls()).toEqual([
      ["claude", "plugin", "uninstall", "review@ai-skills", "--scope", "user"],
    ]);
  });

  test("a reinstall of a legacy record keeps its user host scope", async () => {
    // The legacy record tracks only lint, so asking for lint and test reinstalls.
    await writeLegacyLock(legacyLock("project"), { cwd: projectA, home });
    await installClaude(PROJECT, projectA);
    expect(calls.find((call) => call[2] === "install")).toEqual([
      "claude",
      "plugin",
      "install",
      "review@ai-skills",
      "--scope",
      "user",
    ]);
    const state = await readState("project", { cwd: projectA, home });
    expect(state.plugins.review.agents["claude-code"]?.hostScope).toBe("user");
  });
});

describe("cross-scope uninstall guard", () => {
  test("keeps a user registration another project's receipt still records", async () => {
    // Project B (not the current directory) holds the plugin user-wide: a
    // legacy record, committed into its receipt.
    await installClaude(PROJECT, projectB);
    await editState("project", { cwd: projectB, home }, (plugins) => {
      delete plugins.review!.agents["claude-code"]!.hostScope;
    });
    await installClaude(USER, projectA);
    calls = [];
    const warnings: string[] = [];
    await remove(USER, projectA, (message) => warnings.push(message));
    expect(uninstalls()).toEqual([]);
    expect((await readState("global", { cwd: projectA, home })).plugins.review).toBeUndefined();
  });

  test("uninstalls when every other project records its own project registration", async () => {
    await installClaude(PROJECT, projectB);
    await installClaude(USER, projectA);
    calls = [];
    await remove(USER, projectA);
    expect(uninstalls()).toEqual([
      ["claude", "plugin", "uninstall", "review@ai-skills", "--scope", "user"],
    ]);
  });

  test("an unreadable project receipt keeps the user registration", async () => {
    await installClaude(USER, projectA);
    const broken = join(home, ".ai-skills/state/projects/broken");
    await mkdir(broken, { recursive: true });
    await Bun.write(join(broken, "receipt.json"), "{not json");
    calls = [];
    const warnings: string[] = [];
    await remove(USER, projectA, (message) => warnings.push(message));
    expect(uninstalls()).toEqual([]);
    expect(warnings.some((message) => message.includes("cannot read"))).toBe(true);
  });

  test("doctor cutover uninstalls at the recorded host scope", async () => {
    for (const [install_, expected] of [
      [{ ...legacyRecord, hostScope: "project" as const }, "project"],
      [legacyRecord, "user"],
    ] as const) {
      calls = [];
      await removeLockedAgentProjection(
        "review",
        {
          agents: { "claude-code": install_ },
          installedAt: "2026-07-10T16:00:00.000Z",
          projector: "native",
          repo: "lgtm-hq/ai-skills",
          sha: "v0.0.0-dev",
          vendor: "lgtm-hq",
          version: "0.0.0-dev",
        },
        "claude-code",
        { exec, lockEnvironment: { cwd: projectA, home }, scope: "project", warn: () => {} },
      );
      expect(uninstalls()).toEqual([
        ["claude", "plugin", "uninstall", "review@ai-skills", "--scope", expected],
      ]);
    }
  });
});

describe("refused scopes", () => {
  test.each([
    ["copilot", "native-plugin" as const],
    ["cursor", "native-plugin" as const],
  ])("%s native at project scope runs nothing and writes nothing", async (host, mode) => {
    await expect(
      install(
        { ...claude, ...PROJECT, agents: [host], mode, projector: "native" },
        forbidSkillsCli,
        undefined,
        { cwd: projectA, home },
        { exec, warn: () => {} },
      ),
    ).rejects.toThrow(`${host} native-plugin cannot deliver to project scope`);
    expect(calls).toEqual([]);
    expect(await readdir(home)).toEqual([]);
    expect(await readdir(projectA)).toEqual([]);
  });

  test("a locked project-native Cursor record is refused before the state session", async () => {
    await writeLegacyLock(
      {
        ...legacyLock("project"),
        plugins: {
          review: {
            ...legacyLock("project").plugins.review,
            agents: {
              cursor: {
                files: { ".claude-plugin/plugin.json": "abc" },
                projector: "native" as const,
                root: join(projectA, ".cursor/plugins/local/review"),
              },
            },
          },
        },
      },
      { cwd: projectA, home },
    );
    await expect(
      install(
        { ...claude, ...PROJECT, agents: ["cursor"], projector: null },
        forbidSkillsCli,
        undefined,
        { cwd: projectA, home },
        { exec, warn: () => {} },
      ),
    ).rejects.toThrow("use --mode repo-materialize at project scope");
    expect(calls).toEqual([]);
    expect(await readdir(home)).toEqual([]);
  });

  test("a host scope is valid only on a CLI-native record", () => {
    const lock = (root: string) => ({
      ...legacyLock("project"),
      plugins: {
        review: {
          ...legacyLock("project").plugins.review,
          agents: { "claude-code": { ...legacyRecord, hostScope: "project", root } },
        },
      },
    });
    expect(arePluginEntriesValid(lock("cli:claude-code").plugins)).toBe(true);
    expect(arePluginEntriesValid(lock("/tmp/plugins/review").plugins)).toBe(false);
  });
});
