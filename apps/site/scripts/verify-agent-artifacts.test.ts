import { describe, expect, it } from "vitest";
import { fileURLToPath } from "node:url";
import {
  internalLinkProblems,
  markdownParityProblems,
  provenanceProblems,
  sourceCounts,
} from "./verify-agent-artifacts";

const repoRoot = fileURLToPath(new URL("../../../", import.meta.url));

describe("source counts", () => {
  it("counts the repository catalogs directly", () => {
    const counts = sourceCounts(repoRoot);
    expect(counts.bundles).toBeGreaterThan(0);
    expect(counts.skills).toBeGreaterThan(counts.ungrouped);
    expect(counts.vendors).toBeGreaterThan(0);
  });
});

describe("provenance check", () => {
  it("accepts a full stamp and names each bad field", () => {
    const good = `schema_version: 1\nversion: 1.0.0\ncommit_sha: ${"a".repeat(40)}\nchannel: released\n`;
    expect(provenanceProblems(good)).toEqual([]);
    expect(provenanceProblems("version: 1\ncommit_sha: unknown\nchannel: beta")).toEqual([
      "schema_version",
      "commit_sha",
      "channel",
    ]);
  });
});

describe("Markdown parity check", () => {
  const page = (path: string, mirror?: string) => ({
    path,
    html: mirror
      ? `<link rel="alternate" type="text/markdown" href="/ai-skills/${mirror}">`
      : "<p></p>",
  });

  it("passes when every sourced page and mirror pair up", () => {
    expect(
      markdownParityProblems(
        [
          page("docs/index.html", "docs.md"),
          page("docs/glossary/index.html", "docs/glossary.md"),
          page("skills/commit/index.html", "skills/commit.md"),
          page("skills/index.html"),
          page("index.html"),
        ],
        ["docs.md", "docs/glossary.md", "skills/commit.md"],
        "/ai-skills/",
      ),
    ).toEqual([]);
  });

  it("reports missing alternates, missing mirrors and orphan mirrors", () => {
    expect(
      markdownParityProblems(
        [page("docs/glossary/index.html"), page("docs/adr/index.html", "docs/adr.md")],
        ["docs/orphan.md"],
        "/ai-skills/",
      ),
    ).toEqual([
      "docs/glossary/index.html has no Markdown alternate",
      "docs/adr/index.html points to missing docs/adr.md",
      "docs/orphan.md has no HTML page",
    ]);
  });
});

describe("internal link check", () => {
  const files = ["index.html", "docs/index.html", "docs/glossary/index.html", "docs.md"];
  const page = (path: string, html: string) => ({ path, html });

  it("accepts directory, file and fragment links that resolve", () => {
    const pages = [
      page("index.html", '<a href="/ai-skills/docs/">x</a><a href="#top">x</a><p id="top"></p>'),
      page("docs/index.html", '<a href="glossary/#term">x</a><a href="/ai-skills/docs.md">x</a>'),
      page("docs/glossary/index.html", '<h2 id="term"></h2><a href="https://e.x/#nope">x</a>'),
    ];
    expect(internalLinkProblems(pages, files, "/ai-skills/")).toEqual([]);
  });

  it("reports missing files, missing fragments and links outside the base", () => {
    const pages = [
      page(
        "index.html",
        '<a href="/ai-skills/nope/">x</a><a href="/ai-skills/docs/glossary/#gone">x</a><a href="/other/">x</a>',
      ),
      page("docs/glossary/index.html", ""),
    ];
    expect(internalLinkProblems(pages, files, "/ai-skills/")).toEqual([
      "index.html: /ai-skills/nope/ does not resolve to a built file",
      "index.html: /ai-skills/docs/glossary/#gone names a missing fragment",
      "index.html: /other/ is outside the base /ai-skills/",
    ]);
  });
});
