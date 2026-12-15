import { expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { spawnSync } from "node:child_process";

import { PACKAGE_ROOT } from "../lib/paths.ts";

// Captured at fb3468e613584c2a7ec2aa337ffcda70a196ef63 before conversion and
// re-captured for #579: managed installs explode a local catalog and the skills
// CLI runs only for the explicit --unmanaged handoff, which writes no lock.
// Re-captured for #580: the plugin records formerly in ai-skills-lock.json are
// now the receipt's (`<receipt>`, byte-identical records), and no lock file is
// written into the project. Only the ephemeral fixture-home and catalog
// prefixes are normalized. Re-captured for #581: the legacy `--project` flag
// prints a deprecation notice on stderr, and each agent record also carries
// its delivery `mode` and `scope` (project-scope explode is repo-materialize).
// Round 2 of #581: a project-scope remove also releases the unmodified skill
// store with its last consumer, so the store files no longer remain.
// #582 separates cache schema 2 capability and marker facts in doctor output.
for (const mode of ["source", "dist"]) {
  test(`legacy CLI golden parity (${mode})`, () => {
    const result = spawnSync(
      process.execPath,
      [join(PACKAGE_ROOT, "scripts/golden-scenario.ts"), PACKAGE_ROOT, mode],
      { encoding: "utf8", env: { ...process.env, AI_SKILLS_NO_UPDATE_CHECK: "1" } },
    );
    expect(result.stderr).toBe("");
    expect(result.status).toBe(0);
    expect(JSON.parse(result.stdout)).toEqual(
      JSON.parse(readFileSync(join(PACKAGE_ROOT, "test/fixtures/legacy-golden.json"), "utf8")),
    );
  });
}
