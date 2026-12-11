import { expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { join } from "node:path";

import { CHECKOUT_ROOT } from "../lib/paths.ts";

function isAuthoredJavaScript(path: string): boolean {
  return (
    /\.[cm]?js$/.test(path) &&
    // Existing .gitignore policy: emitted gateway code, dependencies and bakes.
    !/^npm\/ai-skills\/(dist|node_modules|runtime-staging)\//.test(path) &&
    !/^(plugins-baked|npm\/ai-skills\/data\/plugins-baked)\//.test(path)
  );
}

test.each(["js", "mjs", "cjs"])(
  "maintained fixtures cannot introduce authored .%s",
  (extension) => {
    expect(isAuthoredJavaScript(`tests/fixtures/manifest/runner.${extension}`)).toBe(true);
  },
);

test.each([
  "npm/ai-skills/dist/bin/skill.js",
  "npm/ai-skills/node_modules/example/index.js",
  "npm/ai-skills/runtime-staging/launcher.js",
  "plugins-baked/example/script.js",
  "npm/ai-skills/data/plugins-baked/example/script.js",
])("generated artifacts retain their policy: %s", (path) => {
  expect(isAuthoredJavaScript(path)).toBe(false);
});

test("repository contains no authored JavaScript", () => {
  // Authored means tracked or new source; generator-owned vendor bake trees
  // contain upstream scripts and are ignored artifacts, like dist/node_modules.
  const result = spawnSync("git", ["ls-files", "--cached", "--others", "--exclude-standard"], {
    cwd: CHECKOUT_ROOT,
    encoding: "utf8",
  });
  expect(result.status).toBe(0);
  expect(
    result.stdout
      .split("\n")
      .filter((path) => isAuthoredJavaScript(path) && existsSync(join(CHECKOUT_ROOT, path))),
  ).toEqual([]);
});
