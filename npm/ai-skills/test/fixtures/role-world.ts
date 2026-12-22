/**
 * Role-delivery worlds for lifecycle tests: role fixtures, one install call
 * through the public API, and user-scope removal.
 */
import { join } from "node:path";

import type { AdapterPlan, KeptItem, Mode } from "../../lib/adapters/types.ts";
import { removeSkills } from "../../lib/gateway-commands.ts";
import { install } from "../../lib/install.ts";
import { PACKAGE_ROOT } from "../../lib/paths.ts";
import { createRepoWorld, dropRepoWorld, REPO_SKILLS, writeFiles } from "./repo-world.ts";
import type { RepoWorld } from "./repo-world.ts";

export const FIXTURES = join(PACKAGE_ROOT, "test", "fixtures", "roles");
export const PLUGIN = "zeta-alpha";
export const ACCEPT_DEPLOY =
  "apiVersion: ai-skills.dev/v1\noverrides:\n  projection:\n" +
  `    - capability: lgtm-hq/${PLUGIN}:workflow/deploy\n      field: permissions\n`;

export function item(role: KeptItem["role"], id: string, file: string, name = id): KeptItem {
  return { id, name, role, source: join(FIXTURES, file) };
}

export const RULE = item("instruction", "conventions", "always.md");
export const OTHER_RULE = item("instruction", "migrations", "on-request.mdc");
export const DEPLOY = item("workflow", "deploy", "deploy.md");

export async function withWorld<T>(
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

export interface InstallCall {
  exec?: import("../../lib/adapters/shared/native-cli.ts").ExecFn;
  journal?: import("../../lib/journal/recover.ts").JournalHooks;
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
  /** Project directory (default: the world's repository). */
  cwd?: string;
}

/** Install through the public API with local sources. */
export function installWith(world: RepoWorld, call: InstallCall) {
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
    { cwd: call.cwd ?? world.repo, home: world.home },
    {
      ...(call.exec ? { exec: call.exec } : {}),
      ...(call.journal ? { journal: call.journal } : {}),
      profilePath: world.profile,
      ...(call.items === undefined ? {} : { roleItems: call.items }),
      ...(native
        ? {
            hostCapabilities: { cursor: "native" as const, "claude-code": "native" as const },
            sourceRoot: join(world.root, "catalog"),
          }
        : { sourceRoot: null, sourceSkills: world.sources }),
      warn: call.warn ?? (() => {}),
      ...(call.dryRun ? { dryRun: call.dryRun } : {}),
      ...(call.policy === undefined
        ? {}
        : {
            policyInputs: {
              cwd: call.cwd ?? world.repo,
              env: {},
              home: world.home,
              profilePath: world.profile,
              systemPath: join(world.root, "policy.yaml"),
            },
          }),
    },
  );
}

export async function writeCatalog(world: RepoWorld): Promise<void> {
  for (const skill of REPO_SKILLS) {
    await writeFiles(join(world.root, "catalog", "skills", skill), { "SKILL.md": `# ${skill}\n` });
  }
}

export const removeUser = (world: RepoWorld) =>
  removeSkills(
    { agents: [], global: true, project: false, skills: [], yes: true },
    { lockEnvironment: { cwd: world.repo, home: world.home }, warn: () => {} },
  );
