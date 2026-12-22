import { strict as assert } from "node:assert";
import { spawnSync } from "node:child_process";
import { mkdir, mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { PACKAGE_ROOT } from "../lib/paths.ts";
import { runTar } from "./package-tar.ts";

/** Verify an actual archive, in addition to Bun's dry-run listing. */
const root = await mkdtemp(join(tmpdir(), "ai-skills-pack-"));
try {
  const options = { cwd: PACKAGE_ROOT, encoding: "utf8" as const };
  const dryRun = spawnSync(process.execPath, ["pm", "pack", "--dry-run"], options);
  assert.equal(dryRun.status, 0, dryRun.stderr);
  const archive = join(root, "gateway.tgz");
  const packed = spawnSync(process.execPath, ["pm", "pack", "--filename", archive], options);
  assert.equal(packed.status, 0, packed.stderr);
  const files = runTar(archive, "list").trim().split("\n");
  assert(files.includes("package/dist/bin/skill.js"));
  assert(files.includes("package/dist/lib/runtime.js"));
  assert(files.includes("package/dist/lib/migration.js"));
  assert(files.includes("package/dist/lib/exec-in-root.js"));
  assert(files.includes("package/dist/lib/paths.js"));
  assert(!files.some((path) => path.startsWith("package/data/") || path.endsWith(".ts")));
  assert(!files.some((path) => /\/(cli|skills-runner|attestation|update-check)\.js$/.test(path)));
  runTar(archive, { extractTo: root });
  const manifest: { bin: Record<string, string> } = JSON.parse(
    await readFile(join(root, "package/package.json"), "utf8"),
  );
  assert.deepEqual(manifest.bin, { skill: "dist/bin/skill.js", sk: "dist/bin/skill.js" });
  await mkdir(join(root, "empty"));
  const node = Bun.which("node");
  assert(node);
  const result = spawnSync(node, [join(root, "package/dist/bin/skill.js"), "vendors"], {
    cwd: join(root, "empty"),
    encoding: "utf8",
    env: { ...process.env, PATH: "", AI_SKILLS_NO_UPDATE_CHECK: "1", AI_SKILLS_RUNTIME_ROOT: "" },
  });
  assert.equal(result.status, 1, result.stderr);
  assert(result.stderr.includes("Missing packaged runtime"));
  console.log(
    `Pack content PASS: ${files.length} entries, thin emitted launcher; no gateway sources/tests`,
  );
} finally {
  await rm(root, { force: true, recursive: true });
}
