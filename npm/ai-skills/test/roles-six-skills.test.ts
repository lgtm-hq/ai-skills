import { describe, expect, test } from "bun:test";
import { readFile } from "node:fs/promises";
import { join } from "node:path";

import { nodeReadOnlyFs } from "../lib/adapters/fs.ts";
import { ADAPTERS } from "../lib/adapters/index.ts";
import type { Mode, PlanInput, ProjectionAcceptance, Scope } from "../lib/adapters/types.ts";
import { formatPlans } from "../lib/install-plan.ts";
import { readRepoContext } from "../lib/modes/repo.ts";
import { PACKAGE_ROOT } from "../lib/paths.ts";
import { ProjectionRejectedError, UnsupportedCellError } from "../lib/roles/semantics.ts";
import { skillInvocation } from "../lib/roles/skill.ts";
import { createRepoWorld, dropRepoWorld } from "./fixtures/repo-world.ts";
import type { RepoWorld } from "./fixtures/repo-world.ts";

const SKILLS_ROOT = join(PACKAGE_ROOT, "..", "..", "skills");

/** First-party skills that declare `disable-model-invocation: true`. */
const USER_ONLY = [
  "audit-merges",
  "babysit-pr",
  "backlog",
  "implement-issues",
  "jira",
  "sweep-prs",
] as const;

/** Every route each host offers a skill today. */
const ROUTES: Array<[string, Mode, Scope]> = [
  ["claude-code", "native-plugin", "user"],
  ["claude-code", "user-explode", "user"],
  ["claude-code", "repo-materialize", "project"],
  ["codex", "user-explode", "user"],
  ["codex", "repo-materialize", "project"],
  ["cursor", "native-plugin", "user"],
  ["cursor", "user-explode", "user"],
  ["cursor", "repo-materialize", "project"],
];

async function withWorld<T>(run: (world: RepoWorld) => Promise<T>): Promise<T> {
  const world = await createRepoWorld();
  try {
    return await run(world);
  } finally {
    await dropRepoWorld(world);
  }
}

async function input(
  world: RepoWorld,
  skill: string,
  [host, mode, scope]: [string, Mode, Scope],
  acceptances: ProjectionAcceptance[] = [],
): Promise<PlanInput> {
  return {
    env: { cwd: world.repo, home: world.home },
    fs: nodeReadOnlyFs,
    host,
    kept: {
      description: "User-only skills",
      pluginId: "agents",
      publisher: "lgtm-hq",
      skills: [{ name: skill, source: join(SKILLS_ROOT, skill) }],
      version: "1.0.0",
    },
    mode,
    options: {
      copy: true,
      projection: acceptances,
      ...(mode === "repo-materialize" ? { repo: await readRepoContext(world.repo) } : {}),
    },
    owned: [],
    role: "skill",
    scope,
  };
}

describe("the six disable-model-invocation skills", () => {
  test("are exactly the first-party skills that declare the restriction", async () => {
    for (const skill of USER_ONLY) {
      const text = await readFile(join(SKILLS_ROOT, skill, "SKILL.md"), "utf8");
      expect(skillInvocation(text)).toBe("user-only");
    }
  });

  test("keep a user-only route or are rejected under strict projection on every host", async () => {
    await withWorld(async (world) => {
      const outcomes: Record<string, string> = {};
      for (const skill of USER_ONLY) {
        for (const route of ROUTES) {
          const adapter = ADAPTERS.forHost(route[0], route[1])!;
          const key = `${skill} → ${route.join(" ")}`;
          try {
            const plan = await adapter.plan(await input(world, skill, route));
            expect(plan.projections ?? []).toEqual([]);
            outcomes[key] = "kept user-only";
          } catch (error) {
            expect(error).toBeInstanceOf(ProjectionRejectedError);
            const message = (error as Error).message;
            expect(message).toContain(`lgtm-hq/agents:skill/${skill}`);
            expect(message).toContain("lost invocation restriction (user-only → model-invocable)");
            outcomes[key] = "rejected: invocation";
          }
        }
      }
      expect(outcomes).toMatchSnapshot();
      // Claude Code enforces the field; Codex and Cursor are not recorded as enforcing it.
      for (const skill of USER_ONLY) {
        expect(outcomes[`${skill} → claude-code native-plugin user`]).toBe("kept user-only");
        expect(outcomes[`${skill} → codex user-explode user`]).toBe("rejected: invocation");
        expect(outcomes[`${skill} → cursor native-plugin user`]).toBe("rejected: invocation");
      }
    });
  });

  test("an overrides.projection acceptance lets one skill through and is recorded", async () => {
    await withWorld(async (world) => {
      const route: [string, Mode, Scope] = ["cursor", "user-explode", "user"];
      const adapter = ADAPTERS.forHost(route[0], route[1])!;
      const accept = [{ capability: "lgtm-hq/agents:skill/jira", field: "invocation" as const }];
      const plan = await adapter.plan(await input(world, "jira", route, accept));
      // Skill cells carry no evidence yet: the state stays unverified, the loss is named.
      expect(plan.support.state).toBe("unverified");
      expect(plan.support.lostFields).toEqual(["invocation"]);
      expect(plan.projections).toEqual([
        {
          accepted: [
            { effect: "widening", field: "invocation", from: "user-only", to: "model-invocable" },
          ],
          capability: "lgtm-hq/agents:skill/jira",
          host: "cursor",
          id: "jira",
          mode: "user-explode",
          narrowed: [],
          owner: "agents",
          role: "skill",
          scope: "user",
          state: "partial",
        },
      ]);
      // The same acceptance does not cover another capability or another field.
      await expect(adapter.plan(await input(world, "backlog", route, accept))).rejects.toThrow(
        ProjectionRejectedError,
      );
      await expect(
        adapter.plan(
          await input(world, "jira", route, [
            { capability: "lgtm-hq/agents:skill/jira", field: "activation" },
          ]),
        ),
      ).rejects.toThrow(ProjectionRejectedError);
    });
  });

  test("a project request on a user-only CLI route is refused before any op", async () => {
    await withWorld(async (world) => {
      const route: [string, Mode, Scope] = ["copilot", "native-plugin", "project"];
      const adapter = ADAPTERS.forHost(route[0], route[1])!;
      // Accepting the invocation and scope losses never opens a user-wide install
      // for a project request: Copilot has no project-scoped plugins (#584).
      const accept = (["invocation", "scope"] as const).map((field) => ({
        capability: "lgtm-hq/agents:skill/jira",
        field,
      }));
      let error: unknown;
      try {
        await adapter.plan(await input(world, "jira", route, accept));
      } catch (caught) {
        error = caught;
      }
      expect(error).toBeInstanceOf(UnsupportedCellError);
      expect((error as Error).message).toContain(
        "copilot native-plugin cannot deliver to project scope",
      );
      expect((error as Error).message).toContain("use --mode repo-materialize at project scope");
      // At user scope the route delivers where asked: only the accepted loss remains.
      const user = await adapter.plan(
        await input(world, "jira", ["copilot", "native-plugin", "user"], accept),
      );
      expect(user.projections?.map((record) => record.accepted.map((loss) => loss.field))).toEqual([
        ["invocation"],
      ]);
    });
  });

  test("a model-invocable skill is unaffected on every host", async () => {
    await withWorld(async (world) => {
      for (const route of ROUTES) {
        const adapter = ADAPTERS.forHost(route[0], route[1])!;
        const plan = await adapter.plan(await input(world, "commit", route));
        expect(plan.projections ?? []).toEqual([]);
        expect(plan.support.state).not.toBe("partial");
      }
    });
  });
});

describe("dry-run output", () => {
  test("lists each accepted or narrowed loss", async () => {
    await withWorld(async (world) => {
      const route: [string, Mode, Scope] = ["cursor", "user-explode", "user"];
      const accept = [{ capability: "lgtm-hq/agents:skill/jira", field: "invocation" as const }];
      const plan = await ADAPTERS.forHost("cursor", "user-explode")!.plan(
        await input(world, "jira", route, accept),
      );
      expect(formatPlans([plan], { cwd: world.repo, home: world.home })).toContain(
        "projection\tlgtm-hq/agents:skill/jira\taccepted\tinvocation\tuser-only -> model-invocable",
      );
    });
  });
});
