import { describe, expect, test } from "bun:test";
import { readdir, readFile } from "node:fs/promises";
import { join } from "node:path";
import { parse } from "yaml";

import { CLAUDE_CODE_ROLES } from "../lib/adapters/claude-code/roles.ts";
import { CODEX_ROLES } from "../lib/adapters/codex/roles.ts";
import { cursorDropAdapter } from "../lib/adapters/cursor/drop-adapter.ts";
import { CURSOR_ROLES } from "../lib/adapters/cursor/roles.ts";
import { nodeReadOnlyFs } from "../lib/adapters/fs.ts";
import { ADAPTERS } from "../lib/adapters/index.ts";
import { hostRoles } from "../lib/adapters/roles.ts";
import { claudeCliAdapter } from "../lib/adapters/claude-code/cli.ts";
import { skillExplodeAdapter } from "../lib/adapters/shared/skill-explode-adapter.ts";
import type {
  AdapterPlan,
  DestinationAdapter,
  KeptItem,
  Mode,
  PlanInput,
  Scope,
} from "../lib/adapters/types.ts";
import { MODES } from "../lib/adapters/types.ts";
import { modeScopeGate } from "../lib/modes/plan.ts";
import { readRepoContext } from "../lib/modes/repo.ts";
import { PACKAGE_ROOT } from "../lib/paths.ts";
import type { HostRoles, ProjectedRole } from "../lib/roles/cells.ts";
import { PROJECTED_ROLES, roleCell } from "../lib/roles/cells.ts";
import { UnsupportedCellError } from "../lib/roles/semantics.ts";
import { createRepoWorld, dropRepoWorld } from "./fixtures/repo-world.ts";
import type { RepoWorld } from "./fixtures/repo-world.ts";

const FIXTURES = join(PACKAGE_ROOT, "test", "fixtures", "roles");
const REPO_ROOT = join(PACKAGE_ROOT, "..", "..");
const TABLES: HostRoles[] = [CLAUDE_CODE_ROLES, CODEX_ROLES, CURSOR_ROLES];
const OWNER = "role-fixtures";

/** Fixture sources per role and target format, all free of widening losses. */
const ITEMS: Record<string, Array<{ id: string; file: string; dialect?: string }>> = {
  "agents-md": [{ file: "always.md", id: "conventions" }],
  "cursor-agent": [{ file: "reviewer.md", id: "reviewer" }],
  "cursor-command": [
    { file: "ship.md", id: "ship" },
    { file: "summarize.md", id: "summarize" },
  ],
  "cursor-rule": [
    { file: "always.md", id: "conventions" },
    { file: "glob-scoped.md", id: "typescript" },
    { dialect: "cursor-rule", file: "on-request.mdc", id: "migrations" },
  ],
};

function items(role: ProjectedRole, format: string): KeptItem[] {
  return ITEMS[format]!.map(({ dialect, file, id }) => ({
    ...(dialect ? { dialect } : {}),
    id,
    name: id,
    role,
    source: join(FIXTURES, file),
  }));
}

async function withWorld<T>(run: (world: RepoWorld) => Promise<T>): Promise<T> {
  const world = await createRepoWorld();
  try {
    return await run(world);
  } finally {
    await dropRepoWorld(world);
  }
}

async function planInput(
  world: RepoWorld,
  host: string,
  role: ProjectedRole,
  mode: Mode,
  scope: Scope,
  kept: KeptItem[],
): Promise<PlanInput> {
  return {
    env: { cwd: world.repo, home: world.home },
    fs: nodeReadOnlyFs,
    host,
    kept: {
      description: "Role fixtures",
      items: kept,
      pluginId: OWNER,
      publisher: "fixture",
      skills: [],
      version: "1.0.0",
    },
    mode,
    options: {
      allowMarkerBlock: true,
      ...(mode === "repo-materialize" ? { repo: await readRepoContext(world.repo) } : {}),
    },
    owned: [],
    // Native plugins are planned whole; file modes plan one role at a time.
    role: mode === "native-plugin" ? "skill" : role,
    scope,
  };
}

function adapterFor(host: string, mode: Mode): DestinationAdapter | undefined {
  return ADAPTERS.forHost(host, mode);
}

/** Machine-independent view of a plan: what it writes and what it cost. */
function view(plan: AdapterPlan, world: RepoWorld) {
  const show = (path: string) => path.replace(world.repo, "<repo>").replace(world.home, "<home>");
  return {
    blocks: (plan.materialize?.blocks ?? []).map((block) => ({
      body: block.body,
      key: block.key,
      path: show(block.path),
    })),
    lostFields: plan.support.lostFields,
    projections: (plan.projections ?? []).map((record) => ({
      capability: record.capability,
      lost: [...record.accepted, ...record.narrowed],
      state: record.state,
    })),
    state: plan.support.state,
    writes: plan.ops.flatMap((op) =>
      op.kind === "write-file" && !op.shared
        ? [{ content: new TextDecoder().decode(op.content), path: show(op.path) }]
        : [],
    ),
  };
}

const PAIRS: Array<[Mode, Scope]> = [
  ["native-plugin", "user"],
  ["native-plugin", "project"],
  ["user-explode", "user"],
  ["repo-materialize", "project"],
];

describe("every supported cell", () => {
  for (const table of TABLES) {
    for (const role of PROJECTED_ROLES) {
      for (const [mode, scope] of PAIRS) {
        const cell = roleCell(table, role, mode, scope);
        if (cell.state !== "supported") {
          continue;
        }
        test(`${table.host} ${role} ${mode}/${scope} projects deterministically`, async () => {
          await withWorld(async (world) => {
            const adapter = adapterFor(table.host, mode)!;
            const input = await planInput(
              world,
              table.host,
              role,
              mode,
              scope,
              items(role, cell.target!.format),
            );
            const first = view(await adapter.plan(input), world);
            const second = view(await adapter.plan(input), world);
            expect(second).toEqual(first);
            expect(first).toMatchSnapshot();
            // Evidence for the cell exists in the repository.
            for (const record of cell.evidence) {
              expect(await readFile(join(REPO_ROOT, record), "utf8")).toContain(`state: supported`);
            }
          });
        });
      }
    }
  }
});

describe("every unsupported cell", () => {
  test("fails planning with its parity state and writes nothing", async () => {
    await withWorld(async (world) => {
      const seen: string[] = [];
      for (const table of TABLES) {
        for (const role of PROJECTED_ROLES) {
          for (const [mode, scope] of PAIRS) {
            const cell = roleCell(table, role, mode, scope);
            if (cell.state === "supported" || modeScopeGate(mode, scope) !== null) {
              continue;
            }
            const adapter = adapterFor(table.host, mode);
            const kept = [
              { id: "probe", name: "probe", role, source: join(FIXTURES, "reviewer.md") },
            ];
            if (!adapter) {
              // No adapter at all: the registry has no route, matching the cell.
              expect(cell.state).toBe("adapter-missing");
              seen.push(`${table.host}/${role}/${mode}/${scope}=${cell.state}`);
              continue;
            }
            const input = await planInput(world, table.host, role, mode, scope, kept);
            const report = adapter.support({ ...input, localSource: true, role });
            expect(report.route).toBe("unavailable");
            expect(report.state).toBe(cell.state);
            let error: unknown;
            try {
              await adapter.plan(input);
            } catch (caught) {
              error = caught;
            }
            expect(error).toBeInstanceOf(UnsupportedCellError);
            expect((error as UnsupportedCellError).state).toBe(cell.state);
            expect((error as Error).message).toContain("Nothing was written");
            seen.push(`${table.host}/${role}/${mode}/${scope}=${cell.state}`);
          }
        }
      }
      expect(seen.sort()).toMatchSnapshot();
      // Planning is pure: nothing appeared under the home or the repository.
      expect(await readdir(world.home)).toEqual([]);
      expect((await readdir(world.repo)).sort()).toEqual([".git", "README.md"]);
    });
  });

  test("a host without a role table rejects every role as adapter-missing", async () => {
    await withWorld(async (world) => {
      const input = await planInput(world, "copilot", "workflow", "native-plugin", "user", [
        { id: "ship", name: "ship", role: "workflow", source: join(FIXTURES, "ship.md") },
      ]);
      expect(hostRoles("copilot").fallback.state).toBe("adapter-missing");
      await expect(ADAPTERS.get("copilot-cli")!.plan(input)).rejects.toThrow("adapter-missing");
    });
  });

  test("Claude Code registers no role target until a probe invokes one", async () => {
    await withWorld(async (world) => {
      const input = await planInput(world, "claude-code", "specialist", "native-plugin", "user", [
        {
          id: "reviewer",
          name: "reviewer",
          role: "specialist",
          source: join(FIXTURES, "reviewer.md"),
        },
      ]);
      await expect(claudeCliAdapter.plan(input)).rejects.toThrow("is unverified");
      // The rejection names the supported routes on the same host (none here).
      await expect(claudeCliAdapter.plan(input)).rejects.not.toThrow("Supported instead");
    });
  });

  test("an unsupported Cursor cell points to the verified routes", async () => {
    await withWorld(async (world) => {
      const input = await planInput(world, "cursor", "workflow", "native-plugin", "project", [
        { id: "ship", name: "ship", role: "workflow", source: join(FIXTURES, "ship.md") },
      ]);
      await expect(cursorDropAdapter.plan(input)).rejects.toThrow(
        "Supported instead: --mode native-plugin --scope user (commands, verified), " +
          "--mode user-explode --scope user (.cursor/commands, verified), " +
          "--mode repo-materialize --scope project (.cursor/commands, verified)",
      );
    });
  });
});

describe("host tables", () => {
  test("follow the engine's host attribute rules for disable-model-invocation", async () => {
    const attributes = parse(
      await readFile(join(REPO_ROOT, "src/ai_skills_engine/data/host_attributes.yaml"), "utf8"),
    ) as Record<string, { hosts: Record<string, string> }>;
    for (const table of TABLES) {
      expect(table.skillInvocation).toBe(
        attributes["disable-model-invocation"]!.hosts[table.host] === "preserve"
          ? "preserve"
          : "unverified",
      );
    }
    // Cursor rules carry activation fields the engine records as preserved.
    expect(attributes.globs!.hosts.cursor).toBe("preserve");
    expect(attributes.alwaysApply!.hosts.cursor).toBe("preserve");
    // Cursor agent files drop tools: the engine records no preservation.
    expect(attributes.tools!.hosts.cursor).not.toBe("preserve");
  });

  test("a supported cell always names a target and evidence; others never do", () => {
    for (const table of TABLES) {
      for (const role of PROJECTED_ROLES) {
        for (const mode of MODES) {
          for (const scope of ["user", "project"] as const) {
            const cell = roleCell(table, role, mode, scope);
            expect(cell.target !== undefined).toBe(cell.state === "supported");
            if (cell.state === "supported") {
              expect(cell.evidence.length).toBeGreaterThan(0);
            }
            expect(cell.reason.length).toBeGreaterThan(0);
          }
        }
      }
    }
  });

  test("skill-explode support reports supported only for evidenced cells", () => {
    const request = (host: string, role: ProjectedRole, mode: Mode, scope: Scope) =>
      skillExplodeAdapter.support({ host, localSource: true, mode, role, scope });
    expect(request("cursor", "instruction", "user-explode", "user").state).toBe("supported");
    expect(request("codex", "instruction", "repo-materialize", "project").state).toBe("supported");
    expect(request("codex", "specialist", "user-explode", "user").state).toBe("unverified");
    expect(request("claude-code", "workflow", "repo-materialize", "project").route).toBe(
      "unavailable",
    );
  });
});

describe("narrowing on a supported cell", () => {
  test("a model-invocable workflow delivered as a Cursor command is partial with the field", async () => {
    await withWorld(async (world) => {
      const input = await planInput(world, "cursor", "workflow", "user-explode", "user", [
        {
          id: "summarize",
          name: "summarize",
          role: "workflow",
          source: join(FIXTURES, "summarize.md"),
        },
      ]);
      const plan = await skillExplodeAdapter.plan(input);
      expect(plan.support.state).toBe("partial");
      expect(plan.support.lostFields).toEqual(["invocation"]);
      expect(plan.projections?.[0]?.narrowed).toEqual([
        { effect: "narrowing", field: "invocation", from: "model-invocable", to: "user-only" },
      ]);
    });
  });
});
