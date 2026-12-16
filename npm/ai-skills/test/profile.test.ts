import { describe, expect, test } from "bun:test";
import { lstat, mkdir, mkdtemp, readdir, readFile, rm, utimes, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { parse } from "yaml";

import type { AdapterPlan } from "../lib/adapters/types.ts";
import { install } from "../lib/install.ts";
import {
  artifactReceiptLines,
  defaultProfilePath,
  readProfileModes,
  withProfileLock,
  writeProfileModes,
} from "../lib/profile.ts";
import { skillSources } from "./fixtures/state.ts";

async function withDir<T>(run: (dir: string) => Promise<T>): Promise<T> {
  const dir = await mkdtemp(join(tmpdir(), "ai-skills-profile-"));
  try {
    return await run(dir);
  } finally {
    await rm(dir, { force: true, recursive: true });
  }
}

test("doctor accepts empty artifact mappings in existing profiles", async () => {
  await withDir(async (dir) => {
    const path = join(dir, "selection.yaml");
    for (const pins of ["artifacts:", "artifacts: null", "artifacts: {}"]) {
      await writeFile(path, `apiVersion: ai-skills.dev/selection/v1\n${pins}\n`);
      expect(await artifactReceiptLines(path)).toEqual([]);
    }
  });
});

describe("consumer profile modes", () => {
  test("follows the engine's location rule", () => {
    expect(defaultProfilePath({}, "/home/u")).toBe("/home/u/.config/ai-skills/selection.yaml");
    expect(defaultProfilePath({ XDG_CONFIG_HOME: "/xdg" }, "/home/u")).toBe(
      "/xdg/ai-skills/selection.yaml",
    );
    expect(defaultProfilePath({ XDG_CONFIG_HOME: "relative" }, "/home/u")).toBe(
      "/home/u/.config/ai-skills/selection.yaml",
    );
  });

  test("creates the profile, merges modes and keeps the engine's other keys", async () => {
    await withDir(async (dir) => {
      const path = join(dir, "selection.yaml");
      expect(await readProfileModes(path)).toEqual({});
      await writeProfileModes(path, { cursor: "repo-materialize" });
      expect(await readProfileModes(path)).toEqual({ cursor: "repo-materialize" });

      const engine =
        "apiVersion: ai-skills.dev/selection/v1\n" +
        "artifacts:\n  lgtm-hq/review: sha256:" +
        "a".repeat(64) +
        "\n" +
        "exclude:\n  - capability: lgtm-hq/review:skill/lint\n" +
        "deny: []\nmodes:\n  codex: user-explode\n";
      await writeFile(path, engine);
      await writeProfileModes(path, { "claude-code": "native-plugin" });
      const document = parse(await readFile(path, "utf8"));
      expect(document).toEqual({
        apiVersion: "ai-skills.dev/selection/v1",
        artifacts: { "lgtm-hq/review": `sha256:${"a".repeat(64)}` },
        deny: [],
        exclude: [{ capability: "lgtm-hq/review:skill/lint" }],
        modes: { "claude-code": "native-plugin", codex: "user-explode" },
      });
    });
  });

  test("concurrent writers serialize on the profile lock and keep every host", async () => {
    await withDir(async (dir) => {
      const path = join(dir, "selection.yaml");
      await Promise.all(
        (["claude-code", "codex", "copilot", "cursor"] as const).map((host) =>
          writeProfileModes(path, { [host]: "user-explode" }),
        ),
      );
      expect(Object.keys(await readProfileModes(path)).sort()).toEqual([
        "claude-code",
        "codex",
        "copilot",
        "cursor",
      ]);
      await expect(lstat(`${path}.lock`)).rejects.toMatchObject({ code: "ENOENT" });
    });
  });

  test("a stale lock left by a crashed writer is broken", async () => {
    await withDir(async (dir) => {
      const path = join(dir, "selection.yaml");
      await writeFile(`${path}.lock`, "12345\n");
      const old = new Date(Date.now() - 120_000);
      await utimes(`${path}.lock`, old, old);
      await writeProfileModes(path, { codex: "user-explode" });
      expect(await readProfileModes(path)).toEqual({ codex: "user-explode" });
    });
  });

  test("writers that all find one stale lock still serialize", async () => {
    await withDir(async (dir) => {
      const path = join(dir, "selection.yaml");
      await writeFile(`${path}.lock`, "12345\n");
      const old = new Date(Date.now() - 120_000);
      await utimes(`${path}.lock`, old, old);
      await Promise.all(
        (["claude-code", "codex", "copilot", "cursor"] as const).map((host) =>
          writeProfileModes(path, { [host]: "user-explode" }),
        ),
      );
      expect(Object.keys(await readProfileModes(path)).sort()).toEqual([
        "claude-code",
        "codex",
        "copilot",
        "cursor",
      ]);
      expect((await readdir(dir)).sort()).toEqual(["selection.yaml"]);
    });
  });

  test("a breaker paused before removing a stale lock never lets two writers in", async () => {
    await withDir(async (dir) => {
      const path = join(dir, "selection.yaml");
      let active = 0;
      let peak = 0;
      const inside = async (hold: Promise<unknown>) => {
        active += 1;
        peak = Math.max(peak, active);
        await hold;
        active -= 1;
      };
      let releaseOwner!: () => void;
      const ownerHold = new Promise<void>((settle) => (releaseOwner = settle));
      let ownerIn!: () => void;
      const ownerEntered = new Promise<void>((settle) => (ownerIn = settle));
      const owner = withProfileLock(path, async () => {
        ownerIn();
        await inside(ownerHold);
      });
      await ownerEntered;
      const old = new Date(Date.now() - 3_600_000);
      await utimes(`${path}.lock`, old, old);

      let resume!: () => void;
      const resumed = new Promise<void>((settle) => (resume = settle));
      let paused!: () => void;
      const breakerPaused = new Promise<void>((settle) => (paused = settle));
      const breaker = withProfileLock(
        path,
        () => inside(new Promise((settle) => setTimeout(settle, 200))),
        {
          beforeStaleRemoval: async () => {
            paused();
            await resumed;
          },
        },
      );
      await breakerPaused;
      // The paused breaker's guard now looks abandoned by age alone; it must
      // still never be taken from it.
      await utimes(`${path}.lock.guard`, old, old);
      // The owner releases and a successor tries to acquire while the breaker
      // is paused between its age check and its unlink.
      releaseOwner();
      // The successor holds well past the breaker's resume, so any overlap shows.
      const successor = withProfileLock(path, () =>
        inside(new Promise((settle) => setTimeout(settle, 800))),
      ).catch((error: unknown) => error);
      await new Promise((settle) => setTimeout(settle, 300));
      resume();
      await Promise.all([owner, breaker, successor]);
      expect(peak).toBe(1);
    });
  });

  test("a held guard fails closed and names itself, however old it is", async () => {
    await withDir(async (dir) => {
      const path = join(dir, "selection.yaml");
      const guard = `${path}.lock.guard`;
      await writeFile(guard, "crashed\n");
      const old = new Date(Date.now() - 3_600_000);
      await utimes(guard, old, old);
      await expect(
        withProfileLock(path, async () => undefined, {}, { waitMs: 200 }),
      ).rejects.toThrow(guard);
      expect(await readFile(guard, "utf8")).toBe("crashed\n");
    });
  });

  test("release never removes a lock that another writer now holds", async () => {
    await withDir(async (dir) => {
      const path = join(dir, "selection.yaml");
      await withProfileLock(path, async () => {
        // Our lock was broken as stale and a successor took it.
        await writeFile(`${path}.lock`, "successor\n");
      });
      expect(await readFile(`${path}.lock`, "utf8")).toBe("successor\n");
    });
  });

  test("rejects a malformed profile", async () => {
    await withDir(async (dir) => {
      const path = join(dir, "selection.yaml");
      await writeFile(path, "apiVersion: ai-skills.dev/selection/v2\n");
      await expect(readProfileModes(path)).rejects.toThrow("apiVersion must be");
      await writeFile(
        path,
        "apiVersion: ai-skills.dev/selection/v1\nmodes:\n  notepad: user-explode\n",
      );
      await expect(readProfileModes(path)).rejects.toThrow("modes.notepad");
      await writeFile(path, "apiVersion: ai-skills.dev/selection/v1\nmodes:\n  codex: explode\n");
      await expect(readProfileModes(path)).rejects.toThrow("modes.codex");
      await writeFile(path, "apiVersion: a\napiVersion: b\n");
      await expect(readProfileModes(path)).rejects.toThrow();
    });
  });

  test("a host's profile mode picks its delivery when nothing is locked", async () => {
    await withDir(async (dir) => {
      const home = join(dir, "home");
      await mkdir(home, { recursive: true });
      const profilePath = join(dir, "selection.yaml");
      await writeProfileModes(profilePath, { cursor: "user-explode" });
      const plans: AdapterPlan[] = [];
      await install(
        {
          agents: ["cursor"],
          bundle: null,
          copy: false,
          global: true,
          onConflict: null,
          project: false,
          skills: ["lint"],
          vendor: null,
          yes: true,
        },
        undefined,
        undefined,
        { cwd: dir, home },
        {
          dryRun: (composed) => plans.push(...composed),
          profilePath,
          sourceRoot: null,
          sourceSkills: await skillSources(["lint"]),
        },
      );
      expect(plans.map((plan) => [plan.adapter, plan.mode, plan.scope])).toEqual([
        ["skill-explode", "user-explode", "user"],
      ]);
    });
  });
});
