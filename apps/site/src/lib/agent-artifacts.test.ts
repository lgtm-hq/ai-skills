import { describe, expect, it } from "vitest";
import { adoptTxt, countSentence, llmsTxt } from "./agent-docs";
import { buildCatalog, catalogJsonSchema } from "./catalog-json";
import { installRecipes } from "./install";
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
      "Command: `sk --version`",
      "Expected output: `1.2.3`",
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
