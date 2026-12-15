import { describe, expect, test } from "bun:test";
import { spawn } from "node:child_process";
import { join } from "node:path";

import { readReceipt } from "../lib/journal/receipts.ts";
import { recoverState } from "../lib/journal/recover.ts";
import { readExcludeBlock } from "../lib/modes/git-exclude.ts";
import { PACKAGE_ROOT } from "../lib/paths.ts";
import {
  createRepoWorld,
  dropRepoWorld,
  gitStatus,
  readOrNull,
  removeFrom,
} from "./fixtures/repo-world.ts";
import type { RepoWorld } from "./fixtures/repo-world.ts";

const CHILD = join(PACKAGE_ROOT, "test/fixtures/repo-child.ts");

function crashChild(
  world: RepoWorld,
  phase: "during" | "after",
): Promise<{ signal: NodeJS.Signals | null; stderr: string }> {
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, [CHILD, JSON.stringify(world), phase], {
      env: { ...process.env, AI_SKILLS_NO_UPDATE_CHECK: "1" },
      stdio: ["ignore", "ignore", "pipe"],
    });
    let stderr = "";
    child.stderr.on("data", (chunk) => {
      stderr += chunk;
    });
    child.on("error", reject);
    child.on("close", (_code, signal) => resolve({ signal, stderr }));
  });
}

describe("crash during the exclude edit", () => {
  for (const phase of ["during", "after"] as const) {
    test(`recovers through the journal when killed ${phase} the edit`, async () => {
      const world = await createRepoWorld();
      try {
        const env = { cwd: world.repo, home: world.home };
        const exclude = join(world.repo, ".git", "info", "exclude");
        const before = await readOrNull(exclude);
        const result = await crashChild(world, phase);
        expect(result.signal).toBe("SIGKILL");

        await recoverState(env);
        const after = (await readOrNull(exclude)) ?? "";
        const receipt = await readReceipt("project", env);
        if (receipt?.plugins["zeta-alpha"]) {
          // Rolled forward: the whole block is there and the receipt committed.
          expect(readExcludeBlock(after)?.entries.length).toBe(6);
        } else {
          // Compensated: the exclude file is back to its exact bytes.
          expect(after).toBe(before ?? "");
        }
        // Either way nothing the transaction wrote is visible to git.
        expect(await gitStatus(world.repo)).toEqual([]);

        if (receipt?.plugins["zeta-alpha"]) {
          await removeFrom(world);
          expect(await readOrNull(exclude)).toBe(before ?? "");
          expect(await gitStatus(world.repo)).toEqual([]);
        }
      } finally {
        await dropRepoWorld(world);
      }
    });
  }
});
