import { afterAll, beforeAll, describe, expect, test } from "bun:test";
import { createHash } from "node:crypto";
import { spawnSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { cp, mkdir, mkdtemp, realpath, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { delimiter, dirname, join } from "node:path";

import { delegateArtifactCommand } from "../lib/install.ts";
import { CHECKOUT_ROOT, PACKAGE_ROOT } from "../lib/paths.ts";
import { readReceipt } from "../lib/journal/receipts.ts";
import { getLockfilePath } from "../lib/lockfile.ts";
import type { AgentInstall } from "../lib/lockfile.ts";
import type { PackagedRuntime } from "../lib/runtime.ts";

// The launcher must reproduce the engine's result byte for byte; the expected
// kept sets are the same builder-recorded golden the pytest suite asserts.
const GOLDEN = join(CHECKOUT_ROOT, "tests/fixtures/artifacts/golden");
const EXPECTED: {
  cases: {
    name: string;
    exclude: string[];
    deny: string[];
    kept?: { capabilities: string[]; resources: string[] };
    error?: { chain: string; suggest: string[] };
  }[];
} = JSON.parse(
  readFileSync(join(CHECKOUT_ROOT, "tests/fixtures/install/expected-kept.json"), "utf8"),
);

interface Engine {
  root: string;
  python: string;
  env: Record<string, string>;
  work: string;
}

let engine: Engine;

/** Stage the real engine as the bundled payload, with no PATH and a fake home. */
async function stageEngine(): Promise<Engine> {
  const venv = join(
    CHECKOUT_ROOT,
    ".venv",
    ...(process.platform === "win32" ? ["Scripts", "python.exe"] : ["bin", "python3"]),
  );
  if (!existsSync(venv)) {
    throw new Error(`Run \`uv sync\` first: the engine test needs ${venv}`);
  }
  const purelib = spawnSync(
    venv,
    ["-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
    {
      encoding: "utf8",
    },
  ).stdout.trim();
  const root = await mkdtemp(join(tmpdir(), "ai-skills-engine-"));
  const target = `${process.platform === "win32" ? "windows" : process.platform}-${process.arch}`;
  const bundle = join(root, "payloads", target);
  const python =
    process.platform === "win32"
      ? join(bundle, "python", "python.exe")
      : join(bundle, "python", "bin", "python3");
  await mkdir(join(python, ".."), { recursive: true });
  await symlink(await realpath(venv), python);
  await mkdir(join(bundle, "engine"));
  await cp(join(PACKAGE_ROOT, "test/fixtures/engine-entry.py"), join(bundle, "engine/__main__.py"));
  const home = join(root, "home");
  const work = join(root, "work");
  await mkdir(home);
  await mkdir(work);
  return {
    root,
    python,
    work,
    env: {
      PATH: "",
      HOME: home,
      AI_SKILLS_RUNTIME_ROOT: join(root, "payloads"),
      AI_SKILLS_NO_UPDATE_CHECK: "1",
      PYTHONDONTWRITEBYTECODE: "1",
      BUN_RUNTIME_TRANSPILER_CACHE_PATH: "0",
      PYTHONPATH: [join(CHECKOUT_ROOT, "src"), purelib].join(delimiter),
    },
  };
}

/** Run one entry point and capture the full process contract. */
function invoke(argv: string[], env: Record<string, string> = engine.env, cwd = engine.work) {
  const result = spawnSync(argv[0]!, argv.slice(1), {
    cwd,
    env,
    encoding: "utf8",
    timeout: 30000,
  });
  return { status: result.status, stdout: result.stdout, stderr: result.stderr };
}

beforeAll(async () => {
  engine = await stageEngine();
});

afterAll(async () => {
  await rm(engine.root, { recursive: true, force: true });
});

function buildTwoHop(cwd: string) {
  const built = invoke(
    [
      engine.python,
      "-c",
      "from pathlib import Path\nfrom install_helpers import build_two_hop\n" +
        "build_two_hop(Path('source'), Path('artifacts'))",
    ],
    {
      ...engine.env,
      PYTHONPATH: [join(CHECKOUT_ROOT, "tests"), engine.env.PYTHONPATH].join(delimiter),
    },
    cwd,
  );
  expect(built.stderr).toBe("");
  expect(built.status).toBe(0);
}

describe("artifact install delegation", () => {
  test("the launcher applies policy to two re-exports and shared resources", async () => {
    const policy = join(engine.root, "org.yaml");
    buildTwoHop(engine.work);
    await writeFile(
      policy,
      "apiVersion: ai-skills.dev/policy/v1\nvendors: {deny: [github.com/fixture/x]}\n",
    );
    const args = ["install", "--artifacts", "artifacts", "--dry-run", "--json"];
    const env = { ...engine.env, AI_SKILLS_POLICY: policy };
    const direct = invoke([engine.python, "-m", "ai_skills_engine", ...args], env);
    const launcher = invoke([process.execPath, join(PACKAGE_ROOT, "bin/skill.ts"), ...args], env);
    expect(launcher).toEqual(direct);
    expect(launcher.status).toBe(1);
    expect(launcher.stderr).toContain(policy);
    expect(launcher.stderr).toContain("z/tools:skill/helper -> x/tools:resource/script");
    expect(launcher.stderr).toContain("z/tools:skill/first");
  }, 30000);

  for (const item of EXPECTED.cases) {
    test(`launcher preserves the engine result: ${item.name}`, () => {
      const flags = [
        ...item.exclude.flatMap((value) => ["--exclude", value]),
        ...item.deny.flatMap((value) => ["--deny-origin", value]),
      ];
      const args = ["--artifacts", GOLDEN, "--dry-run", "--json", ...flags];
      const direct = invoke([engine.python, "-m", "ai_skills_engine", "install", ...args]);
      const launcher = invoke([
        process.execPath,
        join(PACKAGE_ROOT, "bin/skill.ts"),
        "install",
        ...args,
      ]);
      // The parsed CLI path normalizes an implicit install before forwarding.
      const parsed = invoke([
        process.execPath,
        join(PACKAGE_ROOT, "test/fixtures/run-cli.ts"),
        ...args,
      ]);
      expect(launcher).toEqual(direct);
      expect(parsed).toEqual(direct);
      if (item.kept) {
        expect(direct.status).toBe(0);
        expect(JSON.parse(direct.stdout).kept).toEqual(item.kept);
      } else {
        expect(direct.status).toBe(1);
        expect(direct.stderr).toContain(item.error!.chain);
        for (const suggestion of item.error!.suggest) {
          expect(direct.stderr).toContain(`--exclude ${suggestion}`);
        }
      }
    }, 30000);
  }

  test("digest mismatch exits nonzero through the launcher with nothing written", async () => {
    const corrupt = join(engine.root, "corrupt");
    await cp(GOLDEN, corrupt, { recursive: true });
    await cp(join(GOLDEN, "index.json"), join(corrupt, "fixture--tools.tar"));
    const args = ["install", "--artifacts", corrupt, "--exclude", "package:fixture/tools"];
    const direct = invoke([engine.python, "-m", "ai_skills_engine", ...args]);
    const launcher = invoke([process.execPath, join(PACKAGE_ROOT, "bin/skill.ts"), ...args]);
    expect(launcher).toEqual(direct);
    expect(direct.status).toBe(1);
    expect(direct.stderr).toContain("fixture/tools: digest mismatch: sidecar pin");
    expect(existsSync(join(engine.env.HOME!, ".config"))).toBe(false);
  }, 30000);

  test("without a bundled engine the parsed CLI refuses instead of filtering", () => {
    // A missing payload can never invoke an unmanaged gateway.
    const env = Object.fromEntries(
      Object.entries(engine.env).filter(([key]) => key !== "AI_SKILLS_RUNTIME_ROOT"),
    );
    const result = invoke(
      [process.execPath, join(PACKAGE_ROOT, "bin/skill.ts"), "--exclude", "package:a/b"],
      env,
    );
    expect(result.status).toBe(1);
    expect(result.stderr).toContain("Missing packaged runtime");
    expect(result.stdout).toBe("");
  });

  test("delegation forwards argv unchanged to the resolved runtime", async () => {
    const runtime: PackagedRuntime = { interpreter: "python", entryPoint: "engine" };
    const calls: [PackagedRuntime, string[]][] = [];
    const argv = ["install", "--exclude", "capability:a/b:skill/c", "☃", ""];
    await delegateArtifactCommand(argv, {
      resolveRuntime: () => runtime,
      run: async (selected, forwarded) => {
        calls.push([selected, forwarded]);
      },
    });
    expect(calls).toEqual([[runtime, argv]]);
    await expect(delegateArtifactCommand(argv, { resolveRuntime: () => null })).rejects.toThrow(
      "does not include",
    );
  });
});

test("signed install, optional update, receipts and doctor use the selected package", async () => {
  const artifacts = join(engine.root, "signed");
  const fixtures = join(PACKAGE_ROOT, "test/fixtures/attestation");
  const policy = join(engine.root, "signers.yaml");
  const home = join(engine.root, "signed-home");
  const env = { ...engine.env, HOME: home, AI_SKILLS_POLICY: policy };
  const command = [process.execPath, join(PACKAGE_ROOT, "bin/skill.ts")];
  const install = [...command, "install", "--artifacts", artifacts, "--json"];
  const file = "fixture--tools.tar.sigstore.json";
  await cp(GOLDEN, artifacts, { recursive: true });
  const rules = {
    apiVersion: "ai-skills.dev/policy/v1",
    attestation: {
      required: true,
      trustedRoot: join(fixtures, "private-root.json"),
      identities: [
        {
          origin: "github.com/fixture/artifacts",
          issuer: "https://token.actions.githubusercontent.com",
          san: "https://github.com/fixture/artifacts/.github/workflows/release-artifact.yml@refs/tags/v*",
        },
      ],
    },
  };
  await writeFile(policy, JSON.stringify(rules));
  expect(invoke(install, env).stderr).toContain("missing bundle");
  expect(existsSync(home)).toBe(false);
  await cp(join(fixtures, file), join(artifacts, file));
  const tar = "fixture--tools.tar";
  const bytes = readFileSync(join(artifacts, tar));
  bytes[bytes.length - 1] = 1;
  await writeFile(join(artifacts, tar), bytes);
  await writeFile(
    join(artifacts, tar + ".sha256"),
    createHash("sha256").update(bytes).digest("hex") + "  " + tar + "\n",
  );
  for (const required of [false, true]) {
    rules.attestation.required = required;
    await writeFile(policy, JSON.stringify(rules));
    expect(invoke(install, env).stderr).toContain("subject digest mismatch");
    expect(existsSync(home)).toBe(false);
  }
  await cp(GOLDEN, artifacts, { recursive: true });
  const result = invoke(install, env);
  expect(result.stderr).toBe("");
  expect(result.status).toBe(0);
  const doctor = [...command, "doctor", "-a", "cursor", "--global", "-y"];
  const report = invoke(doctor, env);
  expect(report.stdout).toContain("artifact\tfixture/tools");
  expect(report.stdout).toContain("attestation=verified");
  const profile = JSON.parse(result.stdout).profile.path;
  const before = readFileSync(profile, "utf8");
  rules.attestation.required = false;
  await writeFile(policy, JSON.stringify(rules));
  await writeFile(join(artifacts, file), "{}");
  const update = [...command, "update", "--artifacts", artifacts];
  expect(invoke(update, env).stderr).toContain("invalid signature");
  expect(readFileSync(profile, "utf8")).toBe(before);
  await rm(join(artifacts, file));
  expect(invoke(update, env).status).toBe(0);
  expect(readFileSync(profile, "utf8")).toContain("attestation: none");
  expect(invoke(doctor, env).stdout).toContain("attestation=none");
  await writeFile(profile, before.replace("attestation: verified", "attestation: stale"));
  const stale = invoke(doctor, env);
  expect(stale.stdout).toContain("invalid artifact receipt");
  expect(stale.stdout).toContain("host\tcursor");
  expect(invoke([...doctor, "--repair"], env).stderr).toContain("invalid artifact receipt");
}, 30000);

test("the final re-exporter signs an upstream package under its own origin", async () => {
  const fixtures = join(PACKAGE_ROOT, "test/fixtures/attestation");
  const built = invoke(
    [
      engine.python,
      "-c",
      "from pathlib import Path\nfrom install_helpers import build_two_hop\n" +
        "build_two_hop(Path('reexport-source'), Path('reexport'), " +
        "lambda doc, root: doc['publisher'].update(repo='fixture/artifacts'))",
    ],
    {
      ...engine.env,
      PYTHONPATH: [join(CHECKOUT_ROOT, "tests"), engine.env.PYTHONPATH].join(delimiter),
    },
  );
  expect(built.status).toBe(0);
  await cp(
    join(fixtures, "fixture--tools.tar.sigstore.json"),
    join(engine.work, "reexport/x--tools.tar.sigstore.json"),
  );
  const file = join(engine.root, "reexport.yaml");
  const env = { ...engine.env, AI_SKILLS_POLICY: file };
  const argv = [
    process.execPath,
    join(PACKAGE_ROOT, "bin/skill.ts"),
    "install",
    "--artifacts",
    "reexport",
    "--bundle",
    "x/tools",
    "--dry-run",
  ];
  for (const origin of ["github.com/fixture/x", "github.com/fixture/artifacts"]) {
    await writeFile(
      file,
      JSON.stringify({
        apiVersion: "ai-skills.dev/policy/v1",
        attestation: {
          required: true,
          identities: [
            {
              origin,
              issuer: "https://token.actions.githubusercontent.com",
              san: "https://github.com/fixture/artifacts/.github/workflows/release-artifact.yml@refs/tags/v*",
              trustedRoot: join(fixtures, "private-root.json"),
            },
          ],
        },
      }),
    );
    const result = invoke(argv, env);
    if (origin.endsWith("/x")) expect(result.stderr).toContain("missing origin identity");
    else expect(result.status).toBe(0);
  }
}, 30000);

test("the launcher removes a managed Cursor bundle and restores it on rollback", async () => {
  const home = join(engine.root, "remove-home");
  await mkdir(home);
  const env = { ...engine.env, HOME: home, USERPROFILE: home };
  const sk = (...args: string[]) =>
    invoke([process.execPath, join(PACKAGE_ROOT, "bin/skill.ts"), ...args], env);
  const file = join(home, ".cursor/skills/peer/SKILL.md");
  expect(sk("install", "--global", "--artifacts", GOLDEN, "-a", "cursor", "-y").status).toBe(0);
  const before = readFileSync(file, "utf8");
  expect(sk("remove", "--global", "-a", "cursor", "--bundle", "tools", "-y").status).toBe(0);
  expect(existsSync(file)).toBe(false);
  expect(sk("rollback", "--global").status).toBe(0);
  expect(readFileSync(file, "utf8")).toBe(before);
}, 30000);

async function legacyInstall(home: string, agents: Record<string, AgentInstall>, cwd?: string) {
  const scope = cwd ? "project" : "global";
  const lock = getLockfilePath(scope, { home, cwd });
  await mkdir(dirname(lock), { recursive: true });
  const original = JSON.stringify({
    version: 2,
    scope,
    gatewayVersion: "0.33.0",
    plugins: {
      tools: {
        repo: "fixture/artifacts",
        sha: "v0.33.0",
        vendor: "fixture",
        version: "0.33.0",
        installedAt: "2026-07-10T17:00:00.000Z",
        projector: "explode",
        agents,
      },
    },
  });
  await writeFile(lock, original);
  const env = { ...engine.env, HOME: home, USERPROFILE: home };
  const sk = (...args: string[]) =>
    invoke([process.execPath, join(PACKAGE_ROOT, "bin/skill.ts"), ...args], env, cwd);
  return { lock, original, sk, env };
}

const old = "original gateway skill";
const digest = createHash("sha256").update(old).digest("hex");

test("migrate, update from an artifact, and roll back both generations", async () => {
  const home = join(await realpath(engine.root), "legacy-home");
  const root = join(home, ".cursor/skills");
  const file = join(root, "peer/SKILL.md");
  const receipt = join(home, ".ai-skills/state/user/receipt.json");
  await mkdir(join(root, "peer"), { recursive: true });
  await writeFile(file, old);
  const { lock, original, sk } = await legacyInstall(home, {
    "claude-code": { root: "cli:claude-code", files: {}, projector: "native" },
    cursor: { root, files: { "peer/SKILL.md": digest } },
  });
  expect(sk("update", "--global").status).toBe(0);
  expect(existsSync(receipt)).toBeTrue();
  expect(readFileSync(file, "utf8")).toBe(old);
  const update = () => sk("update", "--global", "--artifacts", GOLDEN);
  await writeFile(file, "local edit");
  expect(update().status).toBe(1);
  expect(readFileSync(file, "utf8")).toBe("local edit");
  await writeFile(file, old);
  expect(update().status).toBe(0);
  expect(readFileSync(file, "utf8")).not.toBe(old);
  const migrated = JSON.parse(readFileSync(receipt, "utf8"));
  expect(migrated.plugins.tools.agents["claude-code"]).toMatchObject({
    root: "cli:claude-code",
    hostScope: "user",
    mode: "native-plugin",
  });
  expect(sk("rollback", "--global").status).toBe(0);
  expect(readFileSync(file, "utf8")).toBe(old);
  expect(sk("rollback", "--global").status).toBe(0);
  expect(readFileSync(lock, "utf8")).toBe(original);
  expect(existsSync(receipt)).toBeFalse();
}, 30000);

for (const layout of ["dotfiles", "checkout"]) {
  test(`migration leaves the linked ${layout} outside gateway ownership`, async () => {
    const home = join(await realpath(engine.root), layout);
    const root = join(home, ".codex/skills");
    const link = layout === "dotfiles" ? root : join(root, "demo");
    const target = join(home, "dev");
    const file = join(target, layout === "dotfiles" ? "demo/SKILL.md" : "SKILL.md");
    await mkdir(dirname(file), { recursive: true });
    await writeFile(file, old);
    await mkdir(dirname(link), { recursive: true });
    await symlink(target, link, "dir");
    const files: Record<string, string> = { "demo/SKILL.md": digest };
    if (layout === "checkout") {
      await mkdir(join(root, "peer"));
      await writeFile(join(root, "peer/SKILL.md"), old);
      files["peer/SKILL.md"] = digest;
    }
    const { sk } = await legacyInstall(home, { codex: { root, files } });
    const result = sk("update");
    expect(result.status).toBe(0);
    expect(result.stdout).toContain(`kept\tlinked\t${link}`);
    const receipt = await readReceipt("global", { home });
    expect(receipt?.paths[join(root, "demo/SKILL.md")]).toBeUndefined();
    expect(receipt?.plugins.tools?.agents.codex?.files["demo/SKILL.md"]).toBeUndefined();
    if (layout === "checkout") {
      expect(receipt?.paths[join(root, "peer/SKILL.md")]?.hash).toBe(digest);
    }
    const list = sk("list", "--artifacts", GOLDEN);
    expect(list.stderr).toBe("");
    expect(list.status).toBe(0);
    if (layout === "checkout") {
      expect(sk("remove", "--global", "--skill", "tools", "-y").status).toBe(0);
      expect(existsSync(join(root, "peer/SKILL.md"))).toBeFalse();
    }
    expect(readFileSync(join(root, "demo/SKILL.md"), "utf8")).toBe(old);
  }, 30000);
}

for (const selector of [["--skill", "tools"], ["--skill=tools"], ["--bundle=tools"]]) {
  test(`project removal accepts ${selector.join(" ")} without an agent`, async () => {
    const home = join(await realpath(engine.root), "project-" + selector.join("-"));
    const cwd = join(home, "repo");
    const root = join(cwd, ".codex/skills");
    const file = join(root, "demo/SKILL.md");
    await mkdir(join(root, "demo"), { recursive: true });
    await writeFile(file, old);
    const { sk } = await legacyInstall(
      home,
      { codex: { root, files: { "demo/SKILL.md": digest } } },
      cwd,
    );
    expect(sk("update", "--project").status).toBe(0);
    expect(sk("remove", "--project", ...selector, "-y").status).toBe(0);
    expect(existsSync(file)).toBeFalse();
    expect((await readReceipt("project", { home, cwd }))?.plugins).toEqual({});
  }, 30000);
}

async function mixedInstall(name: string, content = old) {
  const home = join(await realpath(engine.root), "mixed-" + name);
  const root = join(home, ".codex/skills");
  const tree = join(home, ".cursor/plugins/local/tools");
  const file = join(root, "peer/SKILL.md");
  await mkdir(join(root, "peer"), { recursive: true });
  await mkdir(tree, { recursive: true });
  await writeFile(file, content);
  await writeFile(join(tree, "plugin.json"), old);
  const { sk, env } = await legacyInstall(home, {
    codex: { root, files: { "peer/SKILL.md": createHash("sha256").update(content).digest("hex") } },
    cursor: { root: tree, files: { "plugin.json": digest }, projector: "native" },
  });
  expect(sk("update", "--global").status).toBe(0);
  return { home, tree, file, sk, env };
}

test("mixed removal preserves files imported between engine and gateway removal", async () => {
  // Identical bytes ensure only ownership can prevent the legacy unlink.
  const archive = new Bun.Archive(readFileSync(join(GOLDEN, "fixture--tools.tar")));
  const peer = (await archive.files()).get("packages/fixture/tools/skill/peer/SKILL.md")!;
  const content = await peer.text();
  const { home, tree, file, sk, env } = await mixedInstall("concurrent", content);
  // Removing a second bundle gives the engine work before legacy cleanup.
  buildTwoHop(home);
  const artifacts = join(home, "artifacts");
  expect(
    sk("install", "--global", "--artifacts", artifacts, "--bundle", "x/tools", "-a", "codex", "-y")
      .status,
  ).toBe(0);
  const managed = join(home, ".codex/skills/plain/SKILL.md");
  expect(existsSync(managed)).toBeTrue();
  // Run the competing update after the engine releases the profile lock.
  const result = invoke(
    [
      process.execPath,
      "-e",
      `
        import { handleMigration } from "./lib/migration.ts";
        import { resolvePackagedRuntime, runPackagedRuntime } from "./lib/runtime.ts";
        const runtime = resolvePackagedRuntime();
        const args = ["remove", "--global", "--bundle", "fixture/tools", "--bundle", "x/tools", "-y"];
        await handleMigration(args, async (remove) => {
          await runPackagedRuntime(runtime, remove);
          if (process.exitCode) return;
          await runPackagedRuntime(runtime, ["update", "--global", "--artifacts", process.argv[1]]);
        });
      `,
      GOLDEN,
    ],
    env,
    PACKAGE_ROOT,
  );
  expect(result.status).toBe(0);
  expect(existsSync(managed)).toBeFalse();
  expect(existsSync(tree)).toBeFalse();
  expect(sk("list", "--global", "--artifacts", GOLDEN).stdout).toContain(
    "fixture/tools\tinstalled=0.0.0-fixture",
  );
  expect(readFileSync(file, "utf8")).toBe(content);
}, 30000);

for (const refresh of ["none", "default", "custom", "separate hosts", "native first"]) {
  test(`mixed global removal releases the native tree and files, refresh=${refresh}`, async () => {
    const { home, tree, file, sk } = await mixedInstall(refresh);
    const profile = refresh === "custom" ? ["--profile=" + join(home, "selection.yaml")] : [];
    const remove = (...args: string[]) =>
      sk("remove", "--global", "--bundle", "tools", "-y", ...profile, ...args);
    if (refresh !== "none") {
      expect(sk("update", "--global", "--artifacts", GOLDEN, ...profile).status).toBe(0);
      const updated = readFileSync(file, "utf8");
      expect(updated).not.toBe(old);
      if (refresh === "native first") {
        expect(remove("-a", "cursor", "--keep-generations", "2").status).toBe(0);
        expect(existsSync(tree)).toBeFalse();
        expect(sk("rollback", "--global").status).toBe(0);
        expect(existsSync(tree)).toBeTrue();
        expect(readFileSync(file, "utf8")).toBe(updated);
        expect(sk("rollback", "--global").status).toBe(0);
        expect(readFileSync(file, "utf8")).toBe(old);
        return;
      }
      await writeFile(file, "local edit");
      expect(remove().status).toBe(1);
      expect(existsSync(tree)).toBeTrue();
      await writeFile(file, updated);
    }
    expect(remove("--dry-run").status).toBe(0);
    expect(existsSync(tree)).toBeTrue();
    expect(existsSync(file)).toBeTrue();
    if (refresh === "separate hosts") {
      expect(remove("-a", "codex").status).toBe(0);
      expect(existsSync(tree)).toBeTrue();
      expect(existsSync(file)).toBeFalse();
      // A replacement matching the old lock is no longer gateway-owned.
      await mkdir(dirname(file), { recursive: true });
      await writeFile(file, old);
    }
    expect(remove().status).toBe(0);
    expect(existsSync(tree)).toBeFalse();
    expect(existsSync(file)).toBe(refresh === "separate hosts");
    expect((await readReceipt("global", { home }))?.plugins).toEqual({});
    if (refresh === "default") {
      expect(sk("rollback", "--global").status).toBe(0);
      expect(existsSync(tree)).toBeTrue();
      expect(existsSync(file)).toBeFalse();
      expect(sk("rollback", "--global").status).toBe(0);
      expect(readFileSync(file, "utf8")).not.toBe(old);
    }
  }, 30000);
}

test("strict parity blocks the launcher before writes and doctor emits schema-valid evidence", async () => {
  const home = join(engine.root, "parity-home");
  await mkdir(home);
  const policy = join(home, "policy.yaml");
  await writeFile(policy, "apiVersion: ai-skills.dev/policy/v1\nprovenance: {strict: true}\n");
  const env = { ...engine.env, HOME: home, USERPROFILE: home, PATH: home };
  const command = [process.execPath, join(PACKAGE_ROOT, "bin/skill.ts")];
  const install = [...command, "install", "--global", "--artifacts", GOLDEN, "-a", "codex", "-y"];
  const denied = invoke(install, { ...env, AI_SKILLS_POLICY: policy });
  expect(denied.status).toBe(1);
  expect(denied.stderr).toContain("codex/cli/");
  expect(denied.stderr).toContain("/user/user-explode/skill");
  expect(existsSync(join(home, ".codex"))).toBe(false);
  expect(invoke(install, env).status).toBe(0);
  // A real executable gives an isolated, deterministic --version response.
  await symlink(engine.python, join(home, process.platform === "win32" ? "codex.exe" : "codex"));
  const result = invoke(
    [...command, "doctor", "--report", "--host", "codex", "--yes", "--json"],
    env,
  );
  expect(result.stderr).toBe("");
  expect(result.status).toBe(0);
  const records = JSON.parse(result.stdout);
  const { Ajv2020 } = await import("ajv/dist/2020.js");
  const schema = JSON.parse(
    readFileSync(join(PACKAGE_ROOT, "data/schema/parity.schema.json"), "utf8"),
  );
  expect(new Ajv2020({ strictRequired: false, strictTypes: false }).validate(schema, records)).toBe(
    true,
  );
  expect(records).toEqual([
    {
      host: "codex",
      interface: "cli",
      role: "skill",
      mode: "user-explode",
      scope: "user",
      method: "doctor-report/1",
      state: "unverified",
      observed: "discovered",
      artifactDigest:
        "sha256:" +
        createHash("sha256")
          .update(readFileSync(join(GOLDEN, "fixture--tools.tar")))
          .digest("hex"),
      gatewayVersion: expect.any(String),
      version: expect.stringMatching(/^3\./),
      os: expect.any(String),
      lostFields: [],
      policyMarkers: [],
      checkedOn: expect.any(String),
      recheckBy: expect.any(String),
      notes: "Reason: removal and semantic fidelity were not tested.",
      steps: [
        {
          command: "sk doctor --report",
          exitCode: 0,
          output: "Installed files match receipt.",
          phase: "verify",
        },
      ],
    },
  ]);
  expect(existsSync(join(home, ".ai-skills/doctor.json"))).toBe(false);
}, 30000);

test("Codex can't bypass invocation policy through the launcher or migration", async () => {
  const home = join(engine.root, "codex-user");
  await mkdir(home);
  const env = { ...engine.env, HOME: home, USERPROFILE: home };
  const sk = (...args: string[]) =>
    invoke([process.execPath, join(PACKAGE_ROOT, "bin/skill.ts"), ...args], env);
  const install = ["install", "-a", "codex", "--artifacts", GOLDEN, "-y"];
  const native = ["--mode", "native-plugin"];
  expect(sk(...install, "--project", ...native).stderr).toContain("repo-materialize");
  expect(sk(...install, "--global", ...native).status).toBe(1);
  expect(existsSync(join(home, ".codex"))).toBe(false);
  expect(sk(...install, "--global").status).toBe(0);
  expect(sk("doctor", "-a", "codex").stdout).toContain("mode=user-explode\tplugin-capable=false");
  const file = join(home, ".codex/skills/start/SKILL.md");
  const original = readFileSync(file, "utf8");
  expect(sk("doctor", "--migrate", "codex").status).toBe(1);
  expect(readFileSync(file, "utf8")).toBe(original);
  expect(existsSync(join(home, ".ai-skills/marketplaces/codex"))).toBe(false);
}, 30000);
