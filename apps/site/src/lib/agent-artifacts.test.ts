import { describe, expect, it } from "vitest";
import { adoptTxt, countSentence, llmsTxt } from "./agent-docs";
import { buildCatalog, catalogJsonSchema } from "./catalog-json";
import { installRecipes, managedCommands, registryFallback } from "./install";
import { resolveProvenance, type Provenance } from "./provenance";
import { skillTriggers, type SiteData } from "./site-data";
import { estimateTokens, TOKEN_BUDGETS } from "./tokens";

const SHA = "0123456789abcdef0123456789abcdef01234567";

function fixture(provenance: Partial<Provenance> = {}): SiteData {
  return {
    provenance: {
      schema_version: 1,
      version: "1.2.3",
      commit_sha: SHA,
      channel: "released",
      ...provenance,
    },
    packages: [
      {
        id: "git-pr",
        data: {
          name: "Git",
          description: "Git work.",
          skills: ["commit"],
          order: 0,
          grouped: true,
        },
      },
      {
        id: "other",
        data: { name: "Other", description: "Rest.", skills: ["jira"], order: 1, grouped: false },
      },
    ],
    skills: [
      {
        id: "commit",
        name: "commit",
        description: "Commit guidelines. Use when asked to commit changes. Requires lint.",
        packageId: "git-pr",
        packageName: "Git",
        grouped: true,
      },
      {
        id: "jira",
        name: "jira",
        description: "Jira tickets.",
        packageId: "other",
        packageName: "Other",
        grouped: false,
      },
    ],
    vendors: [
      {
        id: "vendor",
        data: {
          repo: "o/r",
          sha: SHA,
          license: "MIT",
          homepage: "https://example.com",
          order: 0,
          plugins: [{ id: "p", description: "P.", skills: "*" }],
        },
      },
    ],
  };
}

describe("provenance", () => {
  const git = (tags: string) => (args: string[]) => (args[0] === "rev-parse" ? SHA : tags);

  it("is released only when HEAD carries the version tag", () => {
    expect(resolveProvenance("1.2.3", {}, git("v1.2.3\nother")).channel).toBe("released");
    expect(resolveProvenance("1.2.3", {}, git("v1.2.2")).channel).toBe("main-unreleased");
    expect(resolveProvenance("1.2.3", {}, () => undefined)).toMatchObject({
      channel: "main-unreleased",
      commit_sha: "unknown",
    });
  });

  it("honours explicit overrides and ignores invalid ones", () => {
    const env = { SITE_COMMIT_SHA: "f".repeat(40), SITE_CHANNEL: "released" };
    expect(resolveProvenance("1.2.3", env, git(""))).toMatchObject({
      commit_sha: "f".repeat(40),
      channel: "released",
    });
    expect(resolveProvenance("1.2.3", { SITE_CHANNEL: "beta" }, git("")).channel).toBe(
      "main-unreleased",
    );
  });

  it("reads release tags at the stamped commit, not at HEAD", () => {
    const stamped = "e".repeat(40);
    const calls: string[][] = [];
    const tagged = (args: string[]): string => {
      calls.push(args);
      if (args[0] === "rev-parse") return SHA;
      return args[2] === stamped ? "v1.2.3" : "";
    };
    expect(resolveProvenance("1.2.3", { SITE_COMMIT_SHA: stamped }, tagged)).toMatchObject({
      commit_sha: stamped,
      channel: "released",
    });
    expect(calls).toContainEqual(["tag", "--points-at", stamped]);
    expect(calls).not.toContainEqual(["tag", "--points-at", "HEAD"]);
  });
});

describe("llms.txt", () => {
  const text = llmsTxt(fixture());

  it("carries the provenance stamp, rules, refusals and verify command", () => {
    expect(text).toMatch(/^# ai-skills\n\n> /);
    for (const line of [
      "schema_version: 1",
      "version: 1.2.3",
      `commit_sha: ${SHA}`,
      "channel: released",
      "## Always true",
      "## Do not",
      "Managed install: `sk doctor -a cursor`",
      "`lgtm-hq/git-pr` with `attestation=verified`",
      "Native marketplace install (bypasses sk)",
    ]) {
      expect(text).toContain(line);
    }
    expect(text).toContain(countSentence(fixture()));
    expect(countSentence(fixture())).toContain(
      "1 packages (bundles) and 2 first-party skills; 1 of",
    );
  });

  it("keeps at most ten rules and stays within its budget", () => {
    const rules = text.split("## Always true")[1]?.split("##")[0]?.match(/^- /gm) ?? [];
    expect(rules.length).toBeLessThanOrEqual(10);
    expect(estimateTokens(text)).toBeLessThanOrEqual(TOKEN_BUDGETS["llms.txt"]);
  });
});

describe("adopt.txt", () => {
  const text = adoptTxt(fixture({ channel: "main-unreleased" }));

  it("is self-contained: preconditions, decisions, every recipe, packages, verify", () => {
    for (const heading of [
      "## Preconditions",
      "## Decision tree",
      "## Commands",
      "## Verify",
      "## Do not",
    ]) {
      expect(text).toContain(heading);
    }
    for (const recipe of installRecipes("1.2.3", "git-pr")) {
      expect(text).toContain(`### ${recipe.label}`);
      expect(text).toContain(`Verify: ${recipe.verify}`);
      for (const command of recipe.commands) expect(text).toContain(command);
    }
    expect(text).toContain("- `commit`: Commit guidelines.");
    expect(text).toContain("### Other (not in a named package)");
    expect(text).toContain(`\`vendor\`: o/r at \`${SHA}\``);
    expect(text).toContain("channel: main-unreleased");
    expect(estimateTokens(text)).toBeLessThanOrEqual(TOKEN_BUDGETS["llms/adopt.txt"]);
  });
});

describe("catalog.json", () => {
  it("counts named packages, all skills and vendors, with triggers", () => {
    const catalog = buildCatalog(fixture());
    expect(catalog.counts).toEqual({ bundles: 1, skills: 2, ungrouped_skills: 1, vendors: 1 });
    expect(catalog.ungrouped).toEqual(["jira"]);
    expect(catalog.skills[0]).toMatchObject({
      id: "commit",
      bundle: "git-pr",
      triggers: ["Use when asked to commit changes."],
      markdown_url: "https://lgtm-hq.github.io/ai-skills/skills/commit.md",
    });
    expect(catalog.skills[1]?.bundle).toBeNull();
    expect(catalog.vendors[0]?.pinned_url).toBe(`https://github.com/o/r/tree/${SHA}`);
  });

  it("rejects data that breaks the schema", () => {
    const broken = fixture();
    broken.vendors[0]!.data.sha = "short";
    expect(() => buildCatalog(broken)).toThrow();
  });

  it("publishes a JSON Schema", () => {
    const schema = catalogJsonSchema();
    expect(schema.$id).toBe("https://lgtm-hq.github.io/ai-skills/catalog.schema.json");
    expect(schema.type).toBe("object");
    expect(schema.required).toContain("commit_sha");
  });
});

describe("skill triggers", () => {
  it('keeps only "Use ..." sentences', () => {
    expect(
      skillTriggers("Does X. Use when asked to do X. Use for Y, not Z. Requires a token."),
    ).toEqual(["Use when asked to do X.", "Use for Y, not Z."]);
    expect(skillTriggers("No trigger here.")).toEqual([]);
  });
});

describe("token estimate", () => {
  it("rounds characters / 4 up", () => {
    expect(estimateTokens("")).toBe(0);
    expect(estimateTokens("abcde")).toBe(2);
  });
});

describe("install recipes", () => {
  const recipes = installRecipes("1.2.3");

  it("scopes managed installs and verifies them with sk doctor", () => {
    expect(managedCommands("1.2.3", "cursor", "review")).toEqual([
      "bun add --global --ignore-scripts @lgtm-hq/ai-skills@1.2.3",
      "sk install -y --scope user -a cursor --bundle review",
      "sk doctor -a cursor",
    ]);
    for (const recipe of recipes.filter((entry) => entry.path === "managed")) {
      const install = recipe.commands.find((command) => command.startsWith("sk install"));
      expect(install).toMatch(/--scope user/);
      expect(recipe.commands).toContain(
        install?.replace(/^sk install.* -a (\S+).*$/, "sk doctor -a $1"),
      );
      expect(recipe.verify).toContain("attestation=verified");
      expect(recipe.verify).toContain("Do not rely on `sk list`");
    }
  });

  it("marks native recipes as bypassing sk and verifies them without it", () => {
    const native = recipes.filter((entry) => entry.path === "native");
    expect(native.map((entry) => entry.id)).toEqual(["claude-code", "cursor", "copilot"]);
    for (const recipe of native) {
      expect(recipe.summary).toMatch(/bypasses sk/);
      expect(recipe.verify).not.toMatch(/\bsk\b/);
      expect(recipe.commands.join("\n")).not.toMatch(/^sk /m);
    }
  });

  it("pins the Cursor clone and Claude Code to the release tag, and says Copilot tracks main", () => {
    const byId = new Map(recipes.map((recipe) => [recipe.id, recipe]));
    expect(byId.get("cursor")?.commands[0]).toBe(
      "git clone --depth 1 --branch v1.2.3 https://github.com/lgtm-hq/ai-skills.git",
    );
    expect(byId.get("claude-code")?.commands[0]).toContain("@v1.2.3");
    expect(byId.get("copilot")?.note).toContain("tracks main");
  });

  it("names a fallback when the registry lacks the pinned version", () => {
    expect(registryFallback("1.2.3")).toContain("@lgtm-hq/ai-skills@1.2.3");
    expect(registryFallback("1.2.3")).toContain(
      "https://lgtm-hq.github.io/ai-skills/docs/artifacts/#installing-a-pinned-distribution",
    );
  });
});
