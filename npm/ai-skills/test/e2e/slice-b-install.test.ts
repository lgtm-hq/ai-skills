import { afterAll, beforeAll, expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { appendFile, cp, mkdir, mkdtemp, readdir, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { CHECKOUT_ROOT, PACKAGE_ROOT } from "../../lib/paths.ts";

const expected = join(CHECKOUT_ROOT, "tests/fixtures/slice-b/expected");
const kept = JSON.parse(readFileSync(join(expected, "selected.json"), "utf8"));
const zeta = "fx-hub/kit:skill/fx-zeta";
let root: string;
let env: Record<string, string>;

beforeAll(async () => {
  root = await mkdtemp(join(tmpdir(), "slice-b-"));
  const python = join(
    CHECKOUT_ROOT,
    ".venv",
    process.platform === "win32" ? "Scripts/python.exe" : "bin/python3",
  );
  const built = spawnSync(python, [join(CHECKOUT_ROOT, "tests/e2e/gateway.py"), root], {
    encoding: "utf8",
    timeout: 60000,
  });
  expect(built.stderr).toBe("");
  expect(built.status).toBe(0);
  env = JSON.parse(built.stdout);
}, 65000);

afterAll(async () => {
  await rm(root, { recursive: true, force: true });
});

function sk(home: string, ...args: string[]) {
  return spawnSync(
    process.execPath,
    ["run", join(PACKAGE_ROOT, "bin/skill.ts"), ...args, "--global", "--json"],
    {
      cwd: root,
      env: { ...env, HOME: home },
      encoding: "utf8",
      timeout: 30000,
    },
  );
}

function install(home: string, source = join(root, "fx-hub/dist/artifacts")) {
  return sk(
    home,
    "install",
    "--artifacts",
    source,
    "--repo-root",
    home,
    "-a",
    "codex",
    "-y",
    "--exclude",
    "capability:" + zeta,
  );
}

test("org deny traverses both publishers and update replays the saved exclusion", async () => {
  const home = join(root, "home");
  const first = install(home);
  expect(first.stderr).toBe("");
  expect(first.status).toBe(0);
  const profile = join(home, ".config/ai-skills/selection.yaml");
  expect(readFileSync(profile, "utf8")).toContain("- capability: " + zeta);
  const update = sk(home, "update");
  expect(update.stderr).toBe("");
  expect(update.status).toBe(0);
  for (const result of [first, update]) {
    const report = JSON.parse(result.stdout);
    expect(report.kept).toEqual(kept);
    expect(report.removed[zeta]).toContain("excluded by");
    for (const name of ["fx-alpha-plus", "fx-beta"]) {
      expect(report.removed["fx-relay/bundle:skill/" + name]).toContain(
        "denied origin github.com/fixture/fx-upstream",
      );
    }
  }
  expect(await readdir(join(home, ".codex/skills"))).toEqual(["fx-own"]);
}, 65000);

test("unknown locks and changed tar bytes cannot create receipts or destinations", async () => {
  const home = join(root, "fresh");
  await mkdir(home);
  const lock = join(home, "ai-skills.lock");
  const copy = join(home, "artifacts");
  await cp(join(root, "fx-hub/dist/artifacts"), copy, { recursive: true });
  const original = readFileSync(join(root, "fx-hub/ai-skills.lock"), "utf8");
  await writeFile(lock, JSON.stringify({ ...JSON.parse(original), lockVersion: 999 }));
  const unknown = install(home, copy);
  expect(unknown.status).toBe(1);
  expect(unknown.stderr).toContain("unsupported lockVersion 999");
  const wrongPin = JSON.parse(original);
  wrongPin.packages[0].artifactDigest = "sha256:" + "0".repeat(64);
  await writeFile(lock, JSON.stringify(wrongPin));
  const mismatch = install(home, copy);
  expect(mismatch.status).toBe(1);
  expect(mismatch.stderr).toContain("digest mismatch: lock pin");
  await writeFile(lock, original);
  await appendFile(join(copy, "fx-relay--bundle.tar"), "tampered");
  const changed = install(home, copy);
  expect(changed.status).toBe(1);
  expect(changed.stderr).toContain("digest mismatch");
  expect(existsSync(join(home, ".config/ai-skills/selection.yaml"))).toBe(false);
  expect(existsSync(join(home, ".codex"))).toBe(false);
}, 65000);
