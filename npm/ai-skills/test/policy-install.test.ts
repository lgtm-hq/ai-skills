import { afterEach, beforeEach, expect, test } from "bun:test";
import { mkdir, mkdtemp, readFile, readdir, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { runDoctor } from "../lib/doctor.ts";
import { updateSkills } from "../lib/gateway-commands.ts";
import { install } from "../lib/install.ts";
import { readReceipt } from "../lib/journal/receipts.ts";
import { checkCatalogPackage, requireTransport } from "../lib/policy/evaluate.ts";
import { loadPolicy } from "../lib/policy/load.ts";
import { mergePolicy } from "../lib/policy/merge.ts";
import { writeProfileModes } from "../lib/profile.ts";
import { editState, skillSources } from "./fixtures/state.ts";

const api = "apiVersion: ai-skills.dev/policy/v1\n";
const options = {
  agents: ["cursor"],
  bundle: null,
  copy: true,
  global: false,
  project: true,
  skills: ["lint"],
  vendor: null,
  onConflict: null,
  yes: true,
};

let root: string;
let cwd: string;
let home: string;
let systemPath: string;
let profilePath: string;
let env: Record<string, string>;
let sourceSkills: Record<string, string>;

beforeEach(async () => {
  root = await mkdtemp(join(tmpdir(), "ai-skills-policy-"));
  cwd = join(root, "repo");
  home = join(root, "home");
  systemPath = join(root, "policy.yaml");
  profilePath = join(root, "profile.yaml");
  env = {};
  await mkdir(cwd);
  await mkdir(home);
  sourceSkills = await skillSources(["lint"], join(root, "catalog/skills"));
});

afterEach(async () => rm(root, { force: true, recursive: true }));

function inputs() {
  return { cwd, home, env, profilePath, systemPath };
}

function deliver(
  flags: Partial<Parameters<typeof install>[0]> = {},
  extra: Parameters<typeof install>[4] = {},
) {
  return install(
    { ...options, ...flags },
    undefined,
    undefined,
    { cwd, home },
    {
      policyInputs: inputs(),
      sourceRoot: join(root, "catalog"),
      sourceSkills,
      hostCapabilities: { cursor: "native" },
      ...extra,
    },
  );
}

test("all four sources narrow permissions, with no inheritance from artifact files", async () => {
  await writeFile(
    systemPath,
    api +
      "hosts: {cursor: {modes: [repo-materialize, user-explode]}}\n" +
      "roles: {allow: [skill, workflow]}\ntransports: {allow: [npm, file]}\n" +
      "vendors: {allow: [github.com/a/*], deny: [github.com/a/b]}\nprovenance: {strict: true}\n",
  );
  env.AI_SKILLS_POLICY = join(root, "env.yaml");
  await writeFile(
    env.AI_SKILLS_POLICY,
    api +
      "hosts: {cursor: {modes: [native-plugin, repo-materialize]}}\n" +
      "roles: {allow: [skill, instruction]}\nvendors: {deny: [github.com/a/c]}\n" +
      "transports: {allow: [git, file]}\nprovenance: {strict: false}\n",
  );
  const repo = join(cwd, "ai-skills.yaml");
  await writeFile(
    repo,
    "policy: {repoMaterialize: committed, vendors: {allow: [github.com/a/b, github.com/a/d, github.com/b/f]}}\n",
  );
  await writeFile(
    profilePath,
    "apiVersion: ai-skills.dev/selection/v1\npolicy:\n" +
      "  apiVersion: ai-skills.dev/policy/v1\n  vendors: {deny: [github.com/a/e]}\n",
  );
  await writeProfileModes(profilePath, { cursor: "native-plugin" });
  const policy = await loadPolicy(inputs());
  expect(policy.sources).toEqual([systemPath, env.AI_SKILLS_POLICY, repo, profilePath]);
  expect(policy.strict).toBe(true);
  expect(policy.modes.get("cursor")).toEqual(["repo-materialize"]);
  expect(policy.roles).toEqual(["skill"]);
  expect(policy.transports).toEqual(["file"]);
  expect(policy.vendorDenies).toEqual(["github.com/a/b", "github.com/a/c", "github.com/a/e"]);
  expect(() => checkCatalogPackage({ ...policy, strict: false }, "a/b")).toThrow("policy-blocked");
  expect(() => checkCatalogPackage({ ...policy, strict: false }, "b/f")).toThrow("policy-blocked");
  expect(() => checkCatalogPackage({ ...policy, strict: false }, "a/e")).toThrow("policy-blocked");
  expect(() => checkCatalogPackage(policy, "a/d")).toThrow("missing lineage");
  checkCatalogPackage({ ...policy, strict: false }, "a/d");
  expect(() => requireTransport(policy, "unknown")).toThrow("unclassified");
  expect(() => requireTransport(policy, "git")).toThrow(systemPath);
  requireTransport(policy, "file");
});

test("empty intersections stay empty and fingerprints ignore source order", () => {
  const sources = [
    {
      path: "one",
      document: { roles: { allow: ["skill" as const] }, transports: { allow: ["file" as const] } },
    },
    { path: "two", document: { roles: { allow: [] }, transports: { allow: [] } } },
  ];
  const policy = mergePolicy(sources);
  expect(policy.roles).toEqual([]);
  expect(policy.transports).toEqual([]);
  expect(mergePolicy(sources.reverse()).fingerprint).toBe(policy.fingerprint);
  expect(mergePolicy([]).fingerprint).toBeNull();
});

test("repo policy wins over a native probe and profile preference, including in the receipt", async () => {
  await writeProfileModes(profilePath, { cursor: "native-plugin" });
  await writeFile(
    join(cwd, "ai-skills.yaml"),
    "policy: {hosts: {cursor: {modes: [repo-materialize]}}}",
  );
  await writeFile(join(root, "catalog/ai-skills.yaml"), "policy: {trust: {}}");
  await deliver();
  const receipt = await readReceipt("project", { cwd, home });
  expect(receipt?.plugins.lint?.agents.cursor?.mode).toBe("repo-materialize");
  expect(receipt?.fingerprints.policy).toMatch(/^sha256:[a-f0-9]{64}$/);
  expect(receipt?.fingerprints.policy).toBe((await loadPolicy(inputs())).fingerprint);
  expect(await readFile(join(cwd, ".cursor/skills/lint/SKILL.md"), "utf8")).toBe("# lint\n");
});

// Cursor native is user-scope only (#584), so the policy veto is exercised there.
test.each([{ mode: "native-plugin" as const }, { projector: "native" as const }])(
  "an explicit native request fails before state writes and names the policy file %j",
  async (flags) => {
    await writeFile(systemPath, api + "hosts: {cursor: {modes: [user-explode]}}");
    await expect(deliver({ ...flags, global: true, project: false })).rejects.toThrow(systemPath);
    expect(await readdir(home)).toEqual([]);
    expect(await readdir(cwd)).toEqual([]);
  },
);

test.each([
  ["cursor", { mode: "native-plugin" as const }],
  ["cursor", { projector: "native" as const }],
  ["copilot", { mode: "native-plugin" as const }],
])(
  "%s native at project scope is refused before any exec or state write %j",
  async (host, flags) => {
    // Even a policy that allows native cannot open a scope the host evidence refuses.
    await writeFile(
      systemPath,
      api + `hosts: {${host}: {modes: [native-plugin, repo-materialize]}}`,
    );
    const calls: string[][] = [];
    const message = await deliver(
      { ...flags, agents: [host] },
      {
        exec: async (command, args) => {
          calls.push([command, ...args]);
          return { status: 0, stderr: "", stdout: "" };
        },
        hostCapabilities: { [host]: "native" },
      },
    ).then(
      () => "",
      (error: Error) => error.message,
    );
    expect(message).toContain(`${host} native-plugin cannot deliver to project scope`);
    expect(message).toContain("use --mode repo-materialize at project scope");
    expect(calls).toEqual([]);
    expect(await readdir(home)).toEqual([]);
    expect(await readdir(cwd)).toEqual([]);
  },
);

test("markers can veto native even when policy and capability permit it", async () => {
  env.AI_SKILLS_CURSOR_ALLOW_LOCAL_PLUGIN_IMPORTS = "false";
  await writeFile(systemPath, api + "hosts: {cursor: {modes: [native-plugin, user-explode]}}");
  const flags = { project: false, global: true };
  await expect(deliver({ ...flags, projector: "native" })).rejects.toThrow(
    "local-plugin-import-disabled",
  );
  await deliver(flags);
  expect((await readReceipt("global", { cwd, home }))?.plugins.lint?.agents.cursor?.mode).toBe(
    "user-explode",
  );
});

test("no candidate or native source never escapes policy through fallback", async () => {
  await writeFile(systemPath, api + "hosts: {cursor: {modes: [native-plugin]}}");
  await expect(deliver({}, { hostCapabilities: { cursor: "explode" } })).rejects.toThrow(
    "policy-blocked",
  );
  await expect(deliver({}, { sourceRoot: null })).rejects.toThrow("policy-blocked");
  expect(await readReceipt("project", { cwd, home })).toBeNull();
});

test.each([
  "trust: {}",
  "roles: {allow: [typo]}",
  "hosts: {cursor: {modes: [explode]}}",
  "apiVersion: unknown",
  "vendors: {deny: ['wrong origin']}",
  "transports: {allow: []}",
])("malformed or forbidden input stops before catalog lookup: %s", async (fragment) => {
  await writeFile(systemPath, api + fragment);
  await expect(deliver({ bundle: "missing" })).rejects.toThrow(systemPath);
  expect(await readdir(home)).toEqual([]);
});

test("only absent defaults are optional", async () => {
  expect((await loadPolicy(inputs())).sources).toEqual([]);
  env.AI_SKILLS_POLICY = join(root, "missing");
  await expect(loadPolicy(inputs())).rejects.toThrow("missing");
  env = {};
  await symlink(join(root, "absent"), profilePath);
  await expect(loadPolicy(inputs())).rejects.toThrow(profilePath);
  await symlink(join(root, "absent"), systemPath);
  await expect(loadPolicy(inputs())).rejects.toThrow("policy.yaml");
});

test("strict policy refuses a legacy tree without lineage", async () => {
  await writeFile(systemPath, api + "provenance: {strict: true}");
  await expect(deliver()).rejects.toThrow("missing lineage");
  expect(await readdir(home)).toEqual([]);
});

test("explicit native cannot elevate an explode-only probe", async () => {
  await writeFile(systemPath, api + "hosts: {cursor: {modes: [native-plugin]}}");
  await expect(
    deliver(
      { global: true, mode: "native-plugin", project: false },
      { hostCapabilities: undefined, exec: async () => ({ status: 0, stdout: "1", stderr: "" }) },
    ),
  ).rejects.toThrow(systemPath);
  expect(await readReceipt("global", { cwd, home })).toBeNull();
});

test("a new policy vetoes a locked update before projection", async () => {
  await deliver({ mode: "repo-materialize" });
  await editState("project", { cwd, home }, (plugins) => {
    plugins.lint!.version = "old";
  });
  await writeFile(systemPath, api + "hosts: {cursor: {modes: [native-plugin]}}");
  await expect(
    updateSkills(
      { ...options, skills: [] },
      {
        lockEnvironment: { cwd, home },
        policyInputs: inputs(),
        sourceSkills,
      },
    ),
  ).rejects.toThrow(systemPath);
  expect((await readReceipt("project", { cwd, home }))?.generation).toBe(1);
});

test("unmanaged auto-detection cannot skip host restrictions", async () => {
  env.AI_SKILLS_CURSOR_ALLOW_LOCAL_PLUGIN_IMPORTS = "false";
  await expect(deliver({ agents: [], unmanaged: true }, { dryRun: () => {} })).rejects.toThrow(
    "policy-blocked",
  );
});

test("invalid UTF-8 identifies the affected policy or profile", async () => {
  for (const path of [systemPath, profilePath]) {
    await writeFile(path, new Uint8Array([0xff]));
    await expect(loadPolicy(inputs())).rejects.toThrow(`${path}: invalid UTF-8`);
    await rm(path);
  }
});

test("doctor reports an invalid marker without losing other hosts", async () => {
  env.AI_SKILLS_CURSOR_ALLOW_LOCAL_PLUGIN_IMPORTS = "invalid";
  const lines: string[] = [];
  await runDoctor(
    { ...options, agents: ["cursor", "codex"], migrate: null, repair: false },
    { lockEnvironment: { cwd, home }, policyInputs: inputs(), log: (line) => lines.push(line) },
  );
  expect(lines.join("\n")).toContain("markers=invalid");
  expect(lines.join("\n")).toContain("host\tcodex\tcapability=");
  await expect(deliver()).rejects.toThrow("AI_SKILLS_CURSOR_ALLOW_LOCAL_PLUGIN_IMPORTS");
});

test("required provenance stops unsigned catalog delivery before any write", async () => {
  await writeFile(systemPath, api + "attestation: {required: true}\n");
  await expect(deliver()).rejects.toThrow("missing bundle");
  expect(await readdir(home)).toEqual([]);
  expect(await readdir(cwd)).toEqual([]);
});

test("network permission only narrows and denies remote acquisition before transport use", () => {
  const sources = [
    { path: "system", document: { network: "none" as const } },
    { path: "profile", document: { network: "any" as const } },
    { path: "repo", document: { network: "artifact-only" as const } },
  ];
  for (const entries of [
    sources,
    [...sources].reverse(),
    [sources[0]!, sources[1]!],
    [sources[2]!, sources[0]!],
  ]) {
    const policy = mergePolicy(entries);
    expect(policy.network).toBe("none");
    expect(() => requireTransport(policy, "npm")).toThrow("network none");
    requireTransport(policy, "file");
  }
});
