import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { artifactHrefs, resolveSiteLink } from "../../scripts/verify-agent-artifacts";
import { maskMarkdownCode } from "./markdown-code";
import { rewriteMirrorLinks, siteRepoRoot } from "./markdown-mirror";
import { resolveRepoHref } from "./rehype-repo-links";
import { docIdFromPath, docRoute, isPublishedDoc, markdownRoute, skillRoute } from "./routes";

const repoRoot = fileURLToPath(new URL("../../../../", import.meta.url));
const base = "/ai-skills/";
const options = { base, repoRoot };

function walk(dir: string, prefix = ""): string[] {
  return readdirSync(dir).flatMap((name) => {
    const rel = prefix ? `${prefix}/${name}` : name;
    return statSync(join(dir, name)).isDirectory() ? walk(join(dir, name), rel) : [rel];
  });
}

/** The mirror files a build publishes, derived from the sources like the endpoints. */
function publishedMirrors(): Map<string, string> {
  const mirrors = new Map<string, string>();
  for (const rel of walk(join(repoRoot, "docs")).filter(isPublishedDoc)) {
    mirrors.set(markdownRoute(docRoute(docIdFromPath(rel))), join(repoRoot, "docs", rel));
  }
  for (const id of readdirSync(join(repoRoot, "skills"))) {
    mirrors.set(markdownRoute(skillRoute(id)), join(repoRoot, "skills", id, "SKILL.md"));
  }
  return mirrors;
}

describe("mirror link rewriting", () => {
  const source = join(repoRoot, "docs", "README.md");

  it("points published docs at absolute mirror paths and keeps the rest", () => {
    const markdown = [
      "- [Glossary](glossary.md): terms.",
      "- [ADRs](adr/README.md#accepted) and [probe log](parity/probe-log.md?plain=1#L3).",
      '- <a href="artifacts.md">HTML</a> and ![logo](../npm/ai-skills/README.md)',
      "",
      '[ref]: <smoke-test.md> "Smoke"',
      "",
      "Code `[x](glossary.md)` stays.",
      "",
      "```md",
      "[y](glossary.md)",
      "```",
      "[outside](https://example.com/a.md) and [here](#local)",
    ].join("\n");
    expect(rewriteMirrorLinks(markdown, source, options).split("\n")).toEqual([
      "- [Glossary](/ai-skills/docs/glossary.md): terms.",
      "- [ADRs](/ai-skills/docs/adr.md#accepted) and [probe log](https://github.com/lgtm-hq/ai-skills/blob/main/docs/parity/probe-log.md?plain=1#L3).",
      '- <a href="/ai-skills/docs/artifacts.md">HTML</a> and ![logo](https://github.com/lgtm-hq/ai-skills/blob/main/npm/ai-skills/README.md)',
      "",
      '[ref]: </ai-skills/docs/smoke-test.md> "Smoke"',
      "",
      "Code `[x](glossary.md)` stays.",
      "",
      "```md",
      "[y](glossary.md)",
      "```",
      "[outside](https://example.com/a.md) and [here](#local)",
    ]);
  });

  it("keeps query strings when rewriting HTML links too", () => {
    expect(resolveRepoHref("parity/probe-log.md?raw=1#L1", source, options)).toBe(
      "https://github.com/lgtm-hq/ai-skills/blob/main/docs/parity/probe-log.md?raw=1#L1",
    );
    expect(resolveRepoHref("glossary.md?x=1#t", source, options)).toBe(
      "/ai-skills/docs/glossary/?x=1#t",
    );
  });

  it("finds the repository root from apps/site", () => {
    expect(siteRepoRoot(join(repoRoot, "apps", "site"))).toBe(repoRoot.replace(/\/$/, ""));
    expect(() => siteRepoRoot("/")).toThrow(/repository root/);
  });
});

describe("following links from the real mirror URLs", () => {
  const mirrors = publishedMirrors();
  const files = new Set([...mirrors.keys(), "index.html", "llms.txt", "catalog.json"]);
  const indexes = ["docs.md", "docs/adr.md", "docs/parity.md"];

  it.each(indexes)("every same-site link in /ai-skills/%s resolves", (mirror) => {
    const sourceFile = mirrors.get(mirror);
    expect(sourceFile, `${mirror} is published`).toBeDefined();
    const text = rewriteMirrorLinks(
      readFileSync(sourceFile ?? "", "utf8"),
      sourceFile ?? "",
      options,
    );
    const sameSite = artifactHrefs(text).filter((href) => href.startsWith(base));
    expect(sameSite.length).toBeGreaterThan(0);
    for (const href of sameSite) {
      const result = resolveSiteLink(href, mirror, files, base);
      expect(result, `${mirror} -> ${href}`).toMatchObject({ kind: "file" });
    }
  });

  it("every mirror resolves all of its same-site links", () => {
    const broken: string[] = [];
    for (const [mirror, sourceFile] of mirrors) {
      const text = rewriteMirrorLinks(readFileSync(sourceFile, "utf8"), sourceFile, options);
      for (const href of artifactHrefs(text)) {
        const result = resolveSiteLink(href, mirror, files, base);
        if (result.kind === "problem") broken.push(`${mirror}: ${result.problem}`);
      }
    }
    expect(broken).toEqual([]);
  });
});

describe("code spans and the repository root", () => {
  const source = join(repoRoot, "docs", "README.md");

  const spansOf = (text: string): string[] => {
    const { masked, unmask } = maskMarkdownCode(text);
    return [...masked.matchAll(/\uE000\d+\uE001/g)].map((match) => unmask(match[0]));
  };

  it("ends a code span only at a run of the same width", () => {
    expect(spansOf("a ``[x](glossary.md) `literal` `` b")).toEqual([
      "``[x](glossary.md) `literal` ``",
    ]);
    expect(spansOf("`one` and ``two``")).toEqual(["`one`", "``two``"]);
    expect(spansOf("unmatched `` and `x`")).toEqual(["`x`"]);
  });

  it("keeps spans across line breaks in a paragraph, but not across a blank line", () => {
    expect(spansOf("start `example\n[x](glossary.md)\n` end")).toEqual([
      "`example\n[x](glossary.md)\n`",
    ]);
    expect(spansOf("open `here\n\nclosed` later")).toEqual([]);
    expect(spansOf("```md\n[y](glossary.md)\n```")).toEqual(["```md\n[y](glossary.md)\n```"]);
    const { masked, unmask } = maskMarkdownCode("a `b` c\n\n```\nd\n```\n");
    expect(unmask(masked)).toBe("a `b` c\n\n```\nd\n```\n");
  });

  it("rewrites the same link outside code and leaves it inside code", () => {
    const single = "Example: `[x](glossary.md)` and [x](glossary.md).";
    expect(rewriteMirrorLinks(single, source, options)).toBe(
      "Example: `[x](glossary.md)` and [x](/ai-skills/docs/glossary.md).",
    );
    const multi = "Example: `see\n[x](glossary.md)\nhere` and\n[x](glossary.md).";
    expect(rewriteMirrorLinks(multi, source, options)).toBe(
      "Example: `see\n[x](glossary.md)\nhere` and\n[x](/ai-skills/docs/glossary.md).",
    );
    const nested = "See ``[x](glossary.md) `literal` `` and [y](glossary.md).";
    expect(rewriteMirrorLinks(nested, source, options)).toBe(
      "See ``[x](glossary.md) `literal` `` and [y](/ai-skills/docs/glossary.md).",
    );
    expect(rewriteMirrorLinks("[ref]: glossary.md\n`[ref]: glossary.md`", source, options)).toBe(
      "[ref]: /ai-skills/docs/glossary.md\n`[ref]: glossary.md`",
    );
  });

  it("sends links to the repository root to the repository", () => {
    expect(resolveRepoHref("../", source, options)).toBe("https://github.com/lgtm-hq/ai-skills");
    expect(resolveRepoHref("../#readme", source, options)).toBe(
      "https://github.com/lgtm-hq/ai-skills#readme",
    );
  });
});
