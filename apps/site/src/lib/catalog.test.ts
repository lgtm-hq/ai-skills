import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { parse } from "yaml";
import {
  packageBySkill,
  parseBundles,
  parseVendors,
  projectVersion,
  UNGROUPED_ID,
} from "./catalog";
import { markdownSummary, markdownTitle, stripInlineMarkdown } from "./markdown-text";

const repo = new URL("../../../../", import.meta.url);
const readRepo = (path: string): string => readFileSync(new URL(path, repo), "utf8");

describe("ai-skills.yaml", () => {
  const entries = parseBundles(parse(readRepo("ai-skills.yaml")));

  it("keeps file order and appends the ungrouped bucket last", () => {
    expect(entries[0]?.id).toBe("git-pr");
    expect(entries.at(-1)?.id).toBe(UNGROUPED_ID);
    expect(entries.at(-1)?.data.grouped).toBe(false);
    expect(entries.map((entry) => entry.data.order)).toEqual(entries.map((_, index) => index));
  });

  it("assigns every skill to exactly one package", () => {
    const owners = packageBySkill(entries);
    expect(owners.get("commit")?.id).toBe("git-pr");
    expect(() =>
      packageBySkill([
        { id: "a", data: { name: "A", description: "", skills: ["x"], order: 0, grouped: true } },
        { id: "b", data: { name: "B", description: "", skills: ["x"], order: 1, grouped: true } },
      ]),
    ).toThrow(/listed in "a" and "b"/);
  });

  it("names the required id for ungrouped skills", () => {
    const raw = { packages: [{ id: "tools", "x-legacy-ungrouped": true, capabilities: [] }] };
    expect(() => parseBundles(raw)).toThrow(/must use.*other/);
  });

  it("rejects a group that claims the reserved id", () => {
    const raw = { packages: [{ id: "other", name: "O", description: "d", capabilities: [] }] };
    expect(() => parseBundles(raw)).toThrow(/reserved/);
  });
});

describe("ai-skills.yaml", () => {
  it("keeps the full pinned SHA and defaults plugin skills to all", () => {
    const vendors = parseVendors(parse(readRepo("ai-skills.yaml")));
    expect(vendors.length).toBeGreaterThan(0);
    for (const vendor of vendors) expect(vendor.data.sha).toMatch(/^[0-9a-f]{40}$/);
    expect(
      parseVendors({
        vendors: [
          {
            id: "v",
            repo: "o/r",
            sha: "a".repeat(40),
            license: "MIT",
            homepage: "https://example.com",
            mapping: { packages: [{ id: "p", description: " d " }] },
          },
        ],
      })[0]?.data.plugins[0],
    ).toEqual({ id: "p", description: "d", skills: "*" });
  });

  it("rejects a short SHA", () => {
    expect(() =>
      parseVendors({
        vendors: [
          {
            id: "v",
            repo: "o/r",
            sha: "abc",
            license: "MIT",
            homepage: "https://e.x",
            mapping: { packages: [] },
          },
        ],
      }),
    ).toThrow(/sha/);
  });
});

describe("pyproject version", () => {
  it("reads [project] version only", () => {
    expect(
      projectVersion('[tool.x]\nversion = "9"\n[project]\nname = "a"\nversion = "1.2.3"\n'),
    ).toBe("1.2.3");
    expect(() => projectVersion('[project]\nname = "a"\n')).toThrow();
    expect(projectVersion(readRepo("pyproject.toml"))).toMatch(/^\d+\.\d+\.\d+/);
  });
});

describe("Markdown text helpers", () => {
  const body = [
    "# The `sk` [launcher](x.md)",
    "",
    "<!-- note -->",
    "| a | b |",
    "",
    "```sh",
    "echo hidden",
    "```",
    "",
    "First **real** paragraph with `code` and a [link](y.md).",
  ].join("\n");

  it("takes the first H1 as plain text", () => {
    expect(markdownTitle(body, "fallback")).toBe("The sk launcher");
    expect(markdownTitle("no heading", "fallback")).toBe("fallback");
  });

  it("summarizes the first prose paragraph and shortens at a word", () => {
    expect(markdownSummary(body)).toBe("First real paragraph with code and a link.");
    const long = markdownSummary(`# T\n\n${"word ".repeat(80)}`, 40);
    expect(long.length).toBeLessThanOrEqual(40);
    expect(long.endsWith("…")).toBe(true);
  });

  it("strips inline Markdown and HTML", () => {
    expect(stripInlineMarkdown("<b>x</b> _y_ ![alt](i.png)")).toBe("x y alt");
  });
});
