/**
 * Ownership, retirement and confinement of role entries across the install
 * lifecycle (#583 round 2): every scenario runs through the public install,
 * update, remove and rollback functions.
 */
import { describe, expect, test } from "bun:test";
import { mkdir, readFile, rename, symlink, writeFile } from "node:fs/promises";
import { join } from "node:path";

import { ADAPTERS } from "../lib/adapters/index.ts";
import { nodeReadOnlyFs } from "../lib/adapters/fs.ts";
import type { AdapterPlan, KeptItem, Mode } from "../lib/adapters/types.ts";
import { removeSkills, updateSkills } from "../lib/gateway-commands.ts";
import { install } from "../lib/install.ts";
import { assertDistinctRoleDestinations, formatPlans } from "../lib/install-plan.ts";
import { readReceipt, scopeStateDir } from "../lib/journal/receipts.ts";
import { rollbackGeneration } from "../lib/journal/rollback.ts";
import { readExcludeBlock } from "../lib/modes/git-exclude.ts";
import { findMarkerBlock } from "../lib/modes/marker-block.ts";
import { PolicyBlockedError } from "../lib/modes/repo.ts";
import { PACKAGE_ROOT } from "../lib/paths.ts";
import { gateSkills } from "../lib/roles/skill.ts";
import { hostRoles } from "../lib/adapters/roles.ts";
import {
  ageReceipt,
  createRepoWorld,
  dropRepoWorld,
  git,
  gitStatus,
  readOrNull,
  removeFrom,
  REPO_SKILLS,
  updateIn,
  writeFiles,
} from "./fixtures/repo-world.ts";
import type { RepoWorld } from "./fixtures/repo-world.ts";

const FIXTURES = join(PACKAGE_ROOT, "test", "fixtures", "roles");
const PLUGIN = "zeta-alpha";
const ACCEPT_DEPLOY =
  "apiVersion: ai-skills.dev/v1\noverrides:\n  projection:\n" +
  `    - capability: lgtm-hq/${PLUGIN}:workflow/deploy\n      field: permissions\n`;

function item(role: KeptItem["role"], id: string, file: string, name = id): KeptItem {
  return { id, name, role, source: join(FIXTURES, file) };
}

const RULE = item("instruction", "conventions", "always.md");
const OTHER_RULE = item("instruction", "migrations", "on-request.mdc");
const DEPLOY = item("workflow", "deploy", "deploy.md");

async function withWorld<T>(
  tracked: Record<string, string>,
  run: (world: RepoWorld) => Promise<T>,
): Promise<T> {
  const world = await createRepoWorld(tracked);
  try {
    return await run(world);
  } finally {
    await dropRepoWorld(world);
  }
}

interface InstallCall {
  agents: string[];
  /** Omitted: no role inventory is passed (`roleItems` undefined). */
  items?: KeptItem[];
  skills?: string[];
  scope?: "project" | "user";
  mode?: Mode;
  warn?: (message: string) => void;
  dryRun?: (plans: AdapterPlan[]) => void;
  /** Organization policy document (system level) for this install. */
  policy?: string;
}

/** Install through the public API with local sources. */
function installWith(world: RepoWorld, call: InstallCall) {
  const user = call.scope === "user";
  const native = call.mode === "native-plugin";
  return install(
    {
      agents: call.agents,
      allowMarkerBlock: true,
      bundle: null,
      copy: false,
      global: user,
      mode: call.mode ?? (user ? "user-explode" : "repo-materialize"),
      onConflict: null,
      project: !user,
      skills: call.skills ?? [PLUGIN],
      vendor: null,
      yes: true,
    },
    async () => {
      throw new Error("skills CLI must not run");
    },
    () => new Date("2026-12-15T00:00:00.000Z"),
    { cwd: world.repo, home: world.home },
    {
      profilePath: world.profile,
      ...(call.items === undefined ? {} : { roleItems: call.items }),
      ...(native
        ? {
            hostCapabilities: { cursor: "native" as const },
            sourceRoot: join(world.root, "catalog"),
          }
        : { sourceRoot: null, sourceSkills: world.sources }),
      warn: call.warn ?? (() => {}),
      ...(call.dryRun ? { dryRun: call.dryRun } : {}),
      ...(call.policy === undefined
        ? {}
        : {
            policyInputs: {
              cwd: world.repo,
              env: {},
              home: world.home,
              profilePath: world.profile,
              systemPath: join(world.root, "policy.yaml"),
            },
          }),
    },
  );
}

async function writeCatalog(world: RepoWorld): Promise<void> {
  for (const skill of REPO_SKILLS) {
    await writeFiles(join(world.root, "catalog", "skills", skill), { "SKILL.md": `# ${skill}\n` });
  }
}

const removeUser = (world: RepoWorld) =>
  removeSkills(
    { agents: [], global: true, project: false, skills: [], yes: true },
    { lockEnvironment: { cwd: world.repo, home: world.home }, warn: () => {} },
  );

describe("native Cursor role entries are replaced and retired only by their owner", () => {
  test("edits and personal files survive, an unavailable inventory keeps entries", async () => {
    await withWorld({}, async (world) => {
      await writeCatalog(world);
      const rules = join(world.home, ".cursor/plugins/local", PLUGIN, "rules");
      const rule = join(rules, "conventions.mdc");
      const mine = join(rules, "mine.mdc");
      const native = { agents: ["cursor"], mode: "native-plugin" as const, scope: "user" as const };
      await installWith(world, { ...native, items: [RULE] });
      const installed = (await readOrNull(rule))!;
      expect(installed).toContain("alwaysApply: true");
      expect(
        await readOrNull(
          join(world.home, ".cursor/plugins/local", PLUGIN, ".cursor-plugin/plugin.json"),
        ),
      ).toContain(`"name": "${PLUGIN}"`);

      // A second skill without a role inventory leaves the rule and its owner alone.
      await installWith(world, { ...native, skills: REPO_SKILLS });
      expect(await readOrNull(rule)).toBe(installed);
      const receipt = await readReceipt("global", { cwd: world.repo, home: world.home });
      expect(receipt!.paths[rule]?.owner).toBe(PLUGIN);

      // An edited rule is never overwritten; a personal rule is never touched.
      await writeFile(mine, "mine\n");
      await writeFile(rule, "edited\n");
      await expect(
        installWith(world, { ...native, items: [RULE], skills: REPO_SKILLS }),
      ).rejects.toThrow(`Refusing to replace ${rule}: it changed since it was installed`);
      expect(await readOrNull(rule)).toBe("edited\n");

      // An empty inventory retires only intact entries it owns.
      const notes: string[] = [];
      await installWith(world, {
        ...native,
        items: [],
        skills: REPO_SKILLS,
        warn: (line) => notes.push(line),
      });
      expect(await readOrNull(rule)).toBe("edited\n");
      expect(await readOrNull(mine)).toBe("mine\n");
      expect(notes).toContain(`kept ${rule}: it changed since it was installed`);

      await writeFile(rule, installed);
      await installWith(world, { ...native, items: [], skills: REPO_SKILLS });
      expect(await readOrNull(rule)).toBeNull();
      expect(await readOrNull(mine)).toBe("mine\n");
    });
  });

  test("an unowned entry at a destination refuses the plan", async () => {
    await withWorld({}, async (world) => {
      await writeCatalog(world);
      const rules = join(world.home, ".cursor/plugins/local", PLUGIN, "rules");
      const native = { agents: ["cursor"], mode: "native-plugin" as const, scope: "user" as const };
      await installWith(world, { ...native });
      await mkdir(rules, { recursive: true });
      await writeFile(join(rules, "conventions.mdc"), "someone else's\n");
      await expect(installWith(world, { ...native, items: [RULE] })).rejects.toThrow(
        "Destination collision",
      );
      expect(await readOrNull(join(rules, "conventions.mdc"))).toBe("someone else's\n");
      await removeUser(world);
      expect(await readOrNull(join(rules, "conventions.mdc"))).toBe("someone else's\n");
    });
  });
});

describe("file delivery never takes another package's entry", () => {
  test("a second package with the same rule name collides instead of replacing", async () => {
    await withWorld({}, async (world) => {
      await installWith(world, {
        agents: ["cursor"],
        items: [item("instruction", "guide", "always.md")],
      });
      const guide = join(world.repo, ".cursor/rules/guide.mdc");
      const ours = (await readOrNull(guide))!;
      await expect(
        installWith(world, {
          agents: ["cursor"],
          items: [item("instruction", "guide", "glob-scoped.md")],
          skills: ["zeta-beta"],
        }),
      ).rejects.toThrow("Destination collision");
      expect(await readOrNull(guide)).toBe(ours);
      const receipt = await readReceipt("project", { cwd: world.repo, home: world.home });
      expect(receipt!.paths[guide]?.owner).toBe(PLUGIN);
    });
  });

  test("names that differ only in case are one destination", async () => {
    await withWorld({}, async (world) => {
      await expect(
        installWith(world, {
          agents: ["cursor"],
          items: [
            item("instruction", "guide", "always.md"),
            item("instruction", "guide-upper", "glob-scoped.md", "Guide"),
          ],
        }),
      ).rejects.toThrow("both resolve to destination");
      expect(await readOrNull(join(world.repo, ".cursor/rules/guide.mdc"))).toBeNull();
    });
  });

  test("two plans writing one file under different case are refused before applying", () => {
    const plan = (
      pluginId: string,
      paths: string[],
      role = "instruction",
      mode = "repo-materialize",
    ) =>
      ({
        host: "cursor",
        mode,
        ops: paths.map((path) => ({
          content: new Uint8Array(),
          hash: "x",
          kind: "write-file",
          path,
        })),
        pluginId,
        role,
        roots: [`/h/local/${pluginId}`],
      }) as unknown as AdapterPlan;
    expect(() =>
      assertDistinctRoleDestinations([
        plan("a", ["/r/.cursor/rules/Guide.mdc"]),
        plan("b", ["/r/.cursor/rules/guide.mdc"]),
      ]),
    ).toThrow("write the same file");
    // Inside a native plugin tree only its role directories hold role entries.
    expect(() =>
      assertDistinctRoleDestinations([
        plan(
          "a",
          ["/h/local/a/rules/Guide.mdc", "/h/local/a/rules/guide.mdc"],
          "skill",
          "native-plugin",
        ),
      ]),
    ).toThrow("write the same file");
    expect(() =>
      assertDistinctRoleDestinations([
        plan(
          "a",
          [
            "/h/local/a/skills/x/README.md",
            "/h/local/a/skills/x/readme.md",
            "/h/local/a/skills/x/rules/a.md",
            "/h/local/a/skills/x/rules/A.md",
          ],
          "skill",
          "native-plugin",
        ),
      ]),
    ).not.toThrow();
  });
});

describe("role paths stay inside their scope", () => {
  test("a symlinked user rules directory is refused on install and remove", async () => {
    await withWorld({}, async (world) => {
      const outside = join(world.root, "outside-rules");
      await mkdir(outside, { recursive: true });
      await mkdir(join(world.home, ".cursor"), { recursive: true });
      await symlink(outside, join(world.home, ".cursor/rules"));
      await expect(
        installWith(world, { agents: ["cursor"], items: [RULE], scope: "user" }),
      ).rejects.toThrow("symlinked directory");
      expect(await readOrNull(join(outside, "conventions.mdc"))).toBeNull();
    });
    await withWorld({}, async (world) => {
      await installWith(world, { agents: ["cursor"], items: [RULE], scope: "user" });
      const rules = join(world.home, ".cursor/rules");
      const moved = join(world.root, "moved-rules");
      await rename(rules, moved);
      await symlink(moved, rules);
      await expect(removeUser(world)).rejects.toThrow("symlinked directory");
      expect(await readOrNull(join(moved, "conventions.mdc"))).toContain("alwaysApply: true");
    });
  });

  test("a symlinked native plugin tree is refused before anything is written", async () => {
    await withWorld({}, async (world) => {
      await writeCatalog(world);
      const outside = join(world.root, "outside-plugin");
      await mkdir(outside, { recursive: true });
      await mkdir(join(world.home, ".cursor/plugins/local"), { recursive: true });
      await symlink(outside, join(world.home, ".cursor/plugins/local", PLUGIN));
      await expect(
        installWith(world, {
          agents: ["cursor"],
          items: [RULE],
          mode: "native-plugin",
          scope: "user",
        }),
      ).rejects.toThrow("symlinked directory");
      expect(await readOrNull(join(outside, "rules/conventions.mdc"))).toBeNull();
    });
  });

  test("a symlinked native role source is refused", async () => {
    await withWorld({}, async (world) => {
      await writeCatalog(world);
      const linked = join(world.root, "linked.md");
      await symlink(join(FIXTURES, "always.md"), linked);
      await expect(
        installWith(world, {
          agents: ["cursor"],
          items: [{ ...RULE, source: linked }],
          mode: "native-plugin",
          scope: "user",
        }),
      ).rejects.toThrow("needs one regular source file");
    });
  });
});

describe("rollback re-applies the repository's current protection", () => {
  test("a rule tracked since install is not deleted by rollback", async () => {
    await withWorld({}, async (world) => {
      await installWith(world, { agents: ["cursor"], items: [RULE] });
      const rule = join(world.repo, ".cursor/rules/conventions.mdc");
      await git(world.repo, "add", "-f", ".cursor/rules/conventions.mdc");
      const rollback = rollbackGeneration({
        env: { cwd: world.repo, home: world.home },
        report: () => {},
        scope: "project",
      });
      await expect(rollback).rejects.toThrow(PolicyBlockedError);
      expect(await readOrNull(rule)).toContain("alwaysApply: true");
      expect(await gitStatus(world.repo)).toEqual(["A  .cursor/rules/conventions.mdc"]);
    });
  });
});

describe("marker blocks leave nothing behind", () => {
  const codex = (items: KeptItem[] | undefined) => ({ agents: ["codex"], items });

  test("remove deletes a generated AGENTS.md and its exclude entry", async () => {
    await withWorld({}, async (world) => {
      const exclude = join(world.repo, ".git/info/exclude");
      const before = await readOrNull(exclude);
      await installWith(world, codex([RULE]));
      expect(readExcludeBlock((await readOrNull(exclude))!)?.entries).toContain("/AGENTS.md");
      await removeFrom(world);
      expect(await readOrNull(join(world.repo, "AGENTS.md"))).toBeNull();
      expect(await readOrNull(exclude)).toBe(before);
      expect(await gitStatus(world.repo)).toEqual([]);
    });
  });

  test("an empty inventory retires the block and the generated file", async () => {
    await withWorld({}, async (world) => {
      await installWith(world, codex([RULE]));
      await installWith(world, codex([]));
      expect(await readOrNull(join(world.repo, "AGENTS.md"))).toBeNull();
      const receipt = await readReceipt("project", { cwd: world.repo, home: world.home });
      expect(Object.keys(receipt!.configKeys).filter((key) => key.startsWith("marker:"))).toEqual(
        [],
      );
    });
  });

  test("rollback undoes an intact block and keeps edits around it", async () => {
    await withWorld({}, async (world) => {
      const agents = join(world.repo, "AGENTS.md");
      await installWith(world, codex([RULE]));
      await writeFile(agents, `${await readOrNull(agents)}\n## Footer\n`);
      const result = await rollbackGeneration({
        env: { cwd: world.repo, home: world.home },
        report: () => {},
        scope: "project",
      });
      expect(result.kept).toEqual([]);
      const text = (await readOrNull(agents))!;
      expect(findMarkerBlock(text, PLUGIN)).toBeNull();
      expect(text).toBe("\n## Footer\n");
    });
  });

  test("rollback keeps an edited block and reports it", async () => {
    await withWorld({}, async (world) => {
      const agents = join(world.repo, "AGENTS.md");
      await installWith(world, codex([RULE]));
      const text = (await readOrNull(agents))!;
      await writeFile(agents, `${text.replace("Prefer small", "Prefer tiny")}tail\n`);
      const result = await rollbackGeneration({
        env: { cwd: world.repo, home: world.home },
        report: () => {},
        scope: "project",
      });
      expect(result.kept.join("\n")).toContain(`the ai-skills block for ${PLUGIN} was edited`);
      expect(await readOrNull(agents)).toContain("Prefer tiny");
    });
  });
});

describe("only an exact repository acceptance authorizes a widening loss", () => {
  for (const [label, policy] of [
    [
      "a bare ID with an unknown key",
      "overrides:\n  projection:\n    - {capability: deploy, field: permissions, host: codex}\n",
    ],
    [
      "a package-only ID",
      `overrides:\n  projection:\n    - {capability: lgtm-hq/${PLUGIN}, field: permissions}\n`,
    ],
  ] as const) {
    test(`${label} is refused and nothing is written`, async () => {
      await withWorld({ "ai-skills.yaml": policy }, async (world) => {
        await expect(installWith(world, { agents: ["cursor"], items: [DEPLOY] })).rejects.toThrow(
          "needs exactly a fully qualified capability",
        );
        expect(await readOrNull(join(world.repo, ".cursor/commands/deploy.md"))).toBeNull();
      });
    });
  }

  test("an acceptance from a symlinked policy outside the repository is not read", async () => {
    await withWorld({}, async (world) => {
      const outside = join(world.root, "policy.yaml");
      await writeFile(outside, ACCEPT_DEPLOY);
      await symlink(outside, join(world.repo, "ai-skills.yaml"));
      await expect(installWith(world, { agents: ["cursor"], items: [DEPLOY] })).rejects.toThrow(
        "must be a regular file",
      );
      expect(await readOrNull(join(world.repo, ".cursor/commands/deploy.md"))).toBeNull();
    });
  });
});

describe("organization policy allowed roles", () => {
  const policy = (roles: string) =>
    `apiVersion: ai-skills.dev/policy/v1\nroles: {allow: [${roles}]}\n`;

  test("a role the policy does not allow is blocked before planning", async () => {
    await withWorld({}, async (world) => {
      await writeFile(join(world.root, "policy.yaml"), policy("skill"));
      await expect(
        installWith(world, { agents: ["cursor"], items: [RULE, DEPLOY], policy: "system" }),
      ).rejects.toThrow("policy-blocked: role instruction, workflow");
      expect(await readOrNull(join(world.repo, ".cursor/rules/conventions.mdc"))).toBeNull();
      expect(await readReceipt("project", { cwd: world.repo, home: world.home })).toBeNull();
    });
  });

  test("an allowed role is delivered", async () => {
    await withWorld({}, async (world) => {
      await writeFile(join(world.root, "policy.yaml"), policy("skill, instruction"));
      await installWith(world, { agents: ["cursor"], items: [RULE], policy: "system" });
      expect(await readOrNull(join(world.repo, ".cursor/rules/conventions.mdc"))).toContain(
        "alwaysApply: true",
      );
    });
  });
});

describe("skill entrypoints and host configuration fail closed", () => {
  test("a skill without SKILL.md is never delivered as unrestricted", async () => {
    await withWorld({}, async (world) => {
      const source = join(world.root, "no-entry");
      await mkdir(source, { recursive: true });
      await expect(
        gateSkills(nodeReadOnlyFs, [{ name: "no-entry", source }], {
          acceptances: [],
          mode: "user-explode",
          owner: "p",
          roles: hostRoles("cursor"),
          scope: "user",
        }),
      ).rejects.toThrow("cannot read its entrypoint");
    });
  });

  test("a configured CODEX_HOME elsewhere refuses the user instruction", async () => {
    await withWorld({}, async (world) => {
      const plan = (vars: Record<string, string | undefined>) =>
        ADAPTERS.forHost("codex", "user-explode")!.plan({
          env: { cwd: world.repo, home: world.home, vars },
          fs: nodeReadOnlyFs,
          host: "codex",
          kept: { description: "", items: [RULE], pluginId: PLUGIN, skills: [], version: "1" },
          mode: "user-explode",
          options: { allowMarkerBlock: true },
          owned: [],
          role: "instruction",
          scope: "user",
        });
      await expect(plan({ CODEX_HOME: join(world.root, "codex-home") })).rejects.toThrow(
        "CODEX_HOME is set to",
      );
      // The measured default, configured or not, is the supported location.
      for (const vars of [{}, { CODEX_HOME: join(world.home, ".codex") }]) {
        const planned = await plan(vars);
        expect(planned.materialize?.blocks[0]?.path).toBe(join(world.home, ".codex/AGENTS.md"));
      }
      const saved = process.env.CODEX_HOME;
      process.env.CODEX_HOME = join(world.root, "codex-home");
      try {
        await expect(
          installWith(world, { agents: ["codex"], items: [RULE], scope: "user" }),
        ).rejects.toThrow("CODEX_HOME is set to");
      } finally {
        if (saved === undefined) {
          delete process.env.CODEX_HOME;
        } else {
          process.env.CODEX_HOME = saved;
        }
      }
      expect(await readOrNull(join(world.home, ".codex/AGENTS.md"))).toBeNull();
    });
  });
});

describe("install always judges the role inventory", () => {
  test("a role-only install delivers its rule and keeps its owner", async () => {
    await withWorld({}, async (world) => {
      const counts = await installWith(world, { agents: ["cursor"], items: [RULE], skills: [] });
      expect(counts.installed + counts.repaired).toBe(1);
      const rule = join(world.repo, ".cursor/rules/conventions.mdc");
      expect(await readOrNull(rule)).toContain("alwaysApply: true");
      const receipt = await readReceipt("project", { cwd: world.repo, home: world.home });
      expect(receipt!.paths[rule]?.owner).toBe("plugin");
      await removeFrom(world);
      expect(await readOrNull(rule)).toBeNull();
    });
  });

  test("roles requested beside already present skills are delivered or rejected", async () => {
    await withWorld({}, async (world) => {
      await installWith(world, { agents: ["cursor", "codex"], items: [] });
      await installWith(world, { agents: ["cursor"], items: [RULE] });
      expect(await readOrNull(join(world.repo, ".cursor/rules/conventions.mdc"))).toContain(
        "alwaysApply: true",
      );
      // Repeating it is idempotent.
      await installWith(world, { agents: ["cursor"], items: [RULE] });
      await expect(
        installWith(world, { agents: ["codex"], items: [item("workflow", "ship", "ship.md")] }),
      ).rejects.toThrow("workflow → codex (repo-materialize, project) is unverified");
    });
  });
});

describe("projection records and retired roles follow the installed state", () => {
  test("a skill refresh keeps the record of a still-installed widening", async () => {
    await withWorld({ "ai-skills.yaml": ACCEPT_DEPLOY }, async (world) => {
      await installWith(world, { agents: ["cursor"], items: [DEPLOY] });
      const key = `${PLUGIN}/cursor/workflow/deploy`;
      const before = (await readReceipt("project", { cwd: world.repo, home: world.home }))!;
      expect(before.projections?.[key]?.accepted.map((loss) => loss.field)).toEqual([
        "permissions",
      ]);

      await ageReceipt(world);
      await updateIn(world);
      const after = (await readReceipt("project", { cwd: world.repo, home: world.home }))!;
      expect(after.projections?.[key]).toEqual(before.projections?.[key]);
      expect(await readOrNull(join(world.repo, ".cursor/commands/deploy.md"))).not.toBeNull();

      // An interrupted update rolls back to the same records.
      await ageReceipt(world);
      await expect(
        updateSkills(
          { agents: [], global: false, project: true, skills: [], yes: true },
          {
            journal: { failBeforeCommit: true },
            lockEnvironment: { cwd: world.repo, home: world.home },
            sourceRoot: null,
            sourceSkills: world.sources,
            warn: () => {},
          },
        ),
      ).rejects.toThrow("injected failure before commit");
      const recovered = (await readReceipt("project", { cwd: world.repo, home: world.home }))!;
      expect(recovered.projections?.[key]).toEqual(before.projections?.[key]);
    });
  });

  test("a receipt whose loss records are inconsistent is refused on read", async () => {
    await withWorld({ "ai-skills.yaml": ACCEPT_DEPLOY }, async (world) => {
      await installWith(world, { agents: ["cursor"], items: [DEPLOY] });
      const { dir } = await scopeStateDir("project", { cwd: world.repo, home: world.home });
      const path = join(dir, "receipt.json");
      const original = await readFile(path, "utf8");
      const key = `${PLUGIN}/cursor/workflow/deploy`;
      const tamper = async (change: (record: Record<string, unknown>) => void) => {
        const receipt = JSON.parse(original);
        change(receipt.projections[key]);
        await writeFile(path, JSON.stringify(receipt));
        await expect(readReceipt("project", { cwd: world.repo, home: world.home })).rejects.toThrow(
          "Invalid install receipt",
        );
      };
      const losses = (record: Record<string, unknown>) =>
        record.accepted as Array<Record<string, unknown>>;
      await tamper((record) => {
        losses(record)[0]!.effect = "narrowing";
      });
      await tamper((record) => {
        losses(record)[0]!.field = "everything";
      });
      await tamper((record) => {
        record.state = "supported";
      });
      await tamper((record) => {
        record.id = "other";
      });
      await tamper((record) => {
        record.capability = `lgtm-hq/${PLUGIN}:workflow/other`;
      });
      await tamper((record) => {
        record.mode = "anywhere";
      });
      await writeFile(path, original);
      expect(await readReceipt("project", { cwd: world.repo, home: world.home })).not.toBeNull();
    });
  });

  test("a rule dropped from a complete inventory retires; an edited one stays", async () => {
    await withWorld({}, async (world) => {
      await installWith(world, { agents: ["cursor"], items: [RULE, OTHER_RULE] });
      const other = join(world.repo, ".cursor/rules/migrations.mdc");
      expect(await readOrNull(other)).not.toBeNull();
      const plans: AdapterPlan[] = [];
      await installWith(world, {
        agents: ["cursor"],
        dryRun: (out) => plans.push(...out),
        items: [RULE],
      });
      expect(formatPlans(plans, { cwd: world.repo, home: world.home })).toContain(
        "op\tremove-owned\t./.cursor/rules/migrations.mdc",
      );
      await installWith(world, { agents: ["cursor"], items: [RULE] });
      expect(await readOrNull(other)).toBeNull();
      const rule = join(world.repo, ".cursor/rules/conventions.mdc");
      await writeFile(rule, "edited\n");
      await installWith(world, { agents: ["cursor"], items: [] });
      expect(await readOrNull(rule)).toBe("edited\n");
    });
  });

  test("an identical unowned destination keeps its loss record but is not claimed", async () => {
    await withWorld({ "ai-skills.yaml": ACCEPT_DEPLOY }, async (world) => {
      const command = join(world.repo, ".cursor/commands/deploy.md");
      await installWith(world, { agents: ["cursor"], items: [DEPLOY] });
      const rendered = (await readOrNull(command))!;
      await removeFrom(world);
      await mkdir(join(world.repo, ".cursor/commands"), { recursive: true });
      await writeFile(command, rendered);

      const plans: AdapterPlan[] = [];
      await installWith(world, {
        agents: ["cursor"],
        dryRun: (out) => plans.push(...out),
        items: [DEPLOY],
      });
      const text = formatPlans(plans, { cwd: world.repo, home: world.home });
      expect(text).toContain(
        `projection\tlgtm-hq/${PLUGIN}:workflow/deploy\taccepted\tpermissions`,
      );
      expect(text).toContain(`skipped identical ${command}`);

      await installWith(world, { agents: ["cursor"], items: [DEPLOY] });
      const receipt = (await readReceipt("project", { cwd: world.repo, home: world.home }))!;
      expect(receipt.paths[command]).toBeUndefined();
      expect(receipt.projections?.[`${PLUGIN}/cursor/workflow/deploy`]?.accepted).toHaveLength(1);
      expect(await readFile(command, "utf8")).toBe(rendered);
    });
  });
});
